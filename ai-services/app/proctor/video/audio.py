"""Audio side of the server-side proctor check (OA only): decode, find speech, judge the voices.

Recordings are browser webm (VP8 + Opus). The Opus track is decoded with PyAV and resampled to 16 kHz mono int16, the one
rate the speaker embedder and the VAD take. Speech is found with the Silero VAD model that the livekit silero plugin ships
(the same model and thresholds the voice worker and `evaluation/voice_check/replay.py` use), run here synchronously
window by window with onnxruntime: the plugin's stream API is async and tied to a live loop, and importing the plugin
only works on the main thread; a batch job over a file needs neither. If Silero cannot be loaded, a plain energy VAD
takes over (coarser: it hears any loud sound, so its events are marked `details.vad = "energy"` and are not counted).

Memory is bounded: a part is decoded as a stream of chunks, and each 32 ms window is scored as it arrives (only a list of
scores is kept: about 31 floats per second). The audio of a speech segment (its first `max_embed_s`) is read in a second
streaming pass, only when the voice check will run, and embedded one segment at a time.

Speech makes `speech_during_oa` (medium certainty: it may be a TV or the room; provisional and not counted unless
`VideoRules.count_speech_during_oa`). If enough speech is there to learn the
candidate's voice, the existing `VoiceSensor` judges each segment and the ones that sound like someone else make
`other_voice` (provisional: low confidence, so not counted, until calibrated). Audio, voice vectors and words are never
logged or returned; logs carry counts and durations only.
"""
import logging
import os
import threading
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field

import av
import numpy as np

from app.proctor.video.rules import ServerEvent, VideoRules
from app.proctor.voice import SegmentKind, VoiceSegment, VoiceSensor
from app.proctor.voice_embed import TARGET_RATE, VoiceEmbedder

logger = logging.getLogger(__name__)

SILERO_WINDOW = 512  # samples per Silero window at 16 kHz (32 ms): the model's own frame size, not a tunable
_CONTEXT = 64  # samples of context Silero v5 takes before each window
_EPS = 1e-6

_silero_lock = threading.Lock()
_silero_cache: list = []  # [session or None] once tried


def _silero_session():
    """The shared Silero ONNX session (made once), or None when it cannot be loaded.

    The model file is the one the livekit silero plugin ships, found without importing the plugin: importing it registers
    a livekit plugin, which is only allowed on the main thread, and this runs on a worker thread."""
    with _silero_lock:
        if not _silero_cache:
            try:
                import importlib.util
                import onnxruntime

                spec = importlib.util.find_spec("livekit.plugins.silero")
                path = os.path.join(list(spec.submodule_search_locations)[0], "resources", "silero_vad.onnx")
                opts = onnxruntime.SessionOptions()
                opts.inter_op_num_threads = 1
                opts.intra_op_num_threads = 1
                _silero_cache.append(onnxruntime.InferenceSession(path, sess_options=opts,
                                                                  providers=["CPUExecutionProvider"]))
            except Exception as exc:  # missing plugin, file or runtime: use the energy VAD
                logger.warning("proctor audio: silero VAD unavailable (%s), using the energy VAD", type(exc).__name__)
                _silero_cache.append(None)
        return _silero_cache[0]


def _decode_chunks(path: str) -> Iterator[tuple[float, np.ndarray]]:
    """(offset_s, int16 mono 16 kHz chunk) pairs of a recording's first audio track, as they decode.

    `offset_s` is the pts of the first audio frame (the same on every pair). Nothing is yielded for a missing, unreadable or
    audio-less file; a truncated or corrupt tail ends the stream quietly."""
    try:
        container = av.open(path)
    except (av.error.FFmpegError, OSError, ValueError) as exc:
        logger.warning("proctor audio: cannot open recording (%s)", type(exc).__name__)
        return
    try:
        if not container.streams.audio:
            return
        resampler = av.AudioResampler(format="s16", layout="mono", rate=TARGET_RATE)
        offset: float | None = None
        try:
            for frame in container.decode(container.streams.audio[0]):
                if offset is None:
                    offset = max(0.0, frame.time or 0.0)
                for out in resampler.resample(frame):
                    yield offset, out.to_ndarray().reshape(-1)
            if offset is not None:
                for out in resampler.resample(None):
                    yield offset, out.to_ndarray().reshape(-1)
        except (av.error.FFmpegError, OSError, ValueError) as exc:
            logger.info("proctor audio: decode stopped early (%s)", type(exc).__name__)
    finally:
        container.close()


def stream_pcm16k(path: str) -> tuple[float, Iterator[np.ndarray]] | None:
    """(offset_s, iterator of int16 16 kHz mono chunks) or None when there is no decodable audio. Sample i of the stream
    is at part start + offset_s + i / 16000."""
    gen = _decode_chunks(path)
    first = next(gen, None)
    if first is None:
        return None
    offset, chunk = first

    def chunks() -> Iterator[np.ndarray]:
        yield chunk
        for _, c in gen:
            yield c

    return offset, chunks()


def decode_pcm16k(path: str) -> tuple[float, np.ndarray] | None:
    """The whole track in memory (tests and short files; the check itself streams): (offset_s, int16 PCM) or None."""
    s = stream_pcm16k(path)
    if s is None:
        return None
    parts = list(s[1])
    return (s[0], np.concatenate(parts)) if parts else None


def segments_from_scores(scores: np.ndarray, frame_s: float, *, on: float, off: float, min_silence_s: float,
                         min_speech_s: float) -> list[tuple[float, float]]:
    """(start_s, end_s) of speech from per-frame scores, with hysteresis.

    Speech starts at a frame scoring >= `on`; it goes on while frames score >= `off` and ends once `min_silence_s` has
    passed below `off` (the end is the end of the last frame at or above `off`); an open segment ends with the data.
    Segments shorter than `min_speech_s` are dropped."""
    out: list[tuple[float, float]] = []
    start: int | None = None
    last_on = 0
    for i, s in enumerate(scores):
        if start is None:
            if s >= on:
                start, last_on = i, i
        elif s >= off:
            last_on = i
        elif (i - last_on) * frame_s >= min_silence_s - _EPS:
            out.append((start * frame_s, (last_on + 1) * frame_s))
            start = None
    if start is not None:
        out.append((start * frame_s, (last_on + 1) * frame_s))
    return [(a, b) for a, b in out if b - a >= min_speech_s - _EPS]


def _silero_scorer(session) -> Callable[[np.ndarray], float]:
    """A stateful scorer: one 512-sample int16 window in, a speech probability out (Silero v5 ONNX: 64 samples of context +
    the window, and a recurrent state). Float conversion happens per window, never for the whole track."""
    context = np.zeros((1, _CONTEXT), np.float32)
    state = np.zeros((2, 1, 128), np.float32)
    sr = np.array(TARGET_RATE, dtype=np.int64)
    buf = np.zeros((1, _CONTEXT + SILERO_WINDOW), np.float32)

    def score(window: np.ndarray) -> float:
        nonlocal context, state
        buf[:, :_CONTEXT] = context
        buf[0, _CONTEXT:] = window / 32768.0
        prob, state = session.run(None, {"input": buf, "state": state, "sr": sr})
        context = buf[:, -_CONTEXT:].copy()
        return float(prob.item())

    return score


def _energy_score(window: np.ndarray) -> float:
    """Level of a window in dBFS (the energy VAD's score)."""
    rms = float(np.sqrt(np.mean((window.astype(np.float64) / 32768.0) ** 2)))
    return 20.0 * float(np.log10(max(rms, 1e-9)))


def score_stream(chunks: Iterable[np.ndarray], scorer: Callable[[np.ndarray], float]) -> np.ndarray:
    """Score every 512-sample window of a chunked stream (the last one zero-padded). Memory: one chunk + the scores."""
    scores: list[float] = []
    rest = np.zeros(0, np.int16)
    for chunk in chunks:
        buf = np.concatenate([rest, chunk]) if len(rest) else chunk
        n = len(buf) // SILERO_WINDOW * SILERO_WINDOW
        for i in range(0, n, SILERO_WINDOW):
            scores.append(scorer(buf[i:i + SILERO_WINDOW]))
        rest = buf[n:].copy()
    if len(rest):
        scores.append(scorer(np.concatenate([rest, np.zeros(SILERO_WINDOW - len(rest), np.int16)])))
    return np.array(scores, dtype=np.float64)


def find_speech_chunks(chunks: Iterable[np.ndarray], rules: VideoRules = VideoRules()) -> tuple[list[tuple[float, float]], str]:
    """((start_s, end_s) of speech relative to the stream start, name of the VAD used: "silero" or "energy")."""
    session = _silero_session()
    if session is not None:
        scorer, on, off, vad = _silero_scorer(session), rules.vad_on, rules.vad_off, "silero"
    else:
        scorer, on, off, vad = _energy_score, rules.energy_on_db, rules.energy_off_db, "energy"
    scores = score_stream(chunks, scorer)
    segs = segments_from_scores(scores, SILERO_WINDOW / TARGET_RATE, on=on, off=off,
                                min_silence_s=rules.vad_min_silence_s, min_speech_s=rules.vad_min_speech_s)
    return segs, vad


def find_speech(pcm: np.ndarray, rules: VideoRules = VideoRules()) -> list[tuple[float, float]]:
    """(start_s, end_s) of speech in 16 kHz mono int16 PCM, relative to the PCM start. Silero, else the energy VAD."""
    return find_speech_chunks([pcm], rules)[0]


def group_speech(segs: list[tuple[float, float]], merge_s: float) -> list[tuple[float, float, float]]:
    """Merge time-ordered segments closer than `merge_s` to each other: (start, end, speech time inside) per group."""
    groups: list[list[float]] = []
    for a, b in segs:
        if groups and a - groups[-1][1] < merge_s:
            groups[-1][1] = max(groups[-1][1], b)
            groups[-1][2] += b - a
        else:
            groups.append([a, b, b - a])
    return [(g[0], g[1], g[2]) for g in groups]


@dataclass
class AudioResult:
    """What the OA audio check found. `speech_s` is the speech time (VAD) seen; `parts_read` counts parts with audio;
    `enrolled` says the voice sensor learned the candidate's voice (so other voices could be judged)."""

    events: list[ServerEvent] = field(default_factory=list)
    speech_s: float = 0.0
    parts_read: int = 0
    voice_checked: bool = False
    enrolled: bool = False
    vad: str = "silero"


@dataclass
class _Scan:
    start_ts: float  # the part's start (epoch s)
    path: str
    base: float  # start_ts + audio offset: sample 0 of the track
    segs: list[tuple[float, float]]  # absolute (epoch s), overlap with earlier parts removed


def _iter_heads(chunks: Iterable[np.ndarray], windows: list[tuple[int, int]]) -> Iterator[np.ndarray]:
    """For each (lo, hi) sample window (sorted, not overlapping) the samples of a chunked stream, one at a time. A window
    past the end of the stream gives what is there (maybe empty). Memory: about one window."""
    buf, buf_start, w = np.zeros(0, np.int16), 0, 0
    for chunk in chunks:
        if w >= len(windows):
            break
        buf = np.concatenate([buf, chunk])
        while w < len(windows) and windows[w][1] <= buf_start + len(buf):
            lo, hi = windows[w]
            yield buf[max(0, lo - buf_start): hi - buf_start].copy()
            w += 1
        if w < len(windows):
            drop = min(max(0, windows[w][0] - buf_start), len(buf))
            buf, buf_start = buf[drop:], buf_start + drop
    while w < len(windows):
        lo, hi = windows[w]
        yield buf[max(0, lo - buf_start): max(0, hi - buf_start)].copy()
        w += 1


def analyze_audio(parts: list[tuple[float, str]], rules: VideoRules, embedder: VoiceEmbedder | None) -> AudioResult:
    """OA audio check over (part start, file path) pairs.

    Every part's Opus track is decoded as a stream and cut into speech segments (time = part start + audio offset +
    position). Audio before the end of the previous part's audio (overlapping parts) is skipped, so nothing counts twice.
    Close segments become `speech_during_oa` events of at least `speech_min_s` of speech (confidence `speech_conf` with
    Silero; `energy_vad_conf`, not counted, with the energy fallback; counted only with `count_speech_during_oa`). With an embedder and at least `enroll_min_s` of
    speech in all, each segment's head is embedded and judged by a `VoiceSensor` ("answer" segments, no AI in OA), in
    time order; each signal becomes a provisional `other_voice` event (confidence below `counted_min_conf`: not counted)."""
    result = AudioResult()
    scans: list[_Scan] = []
    last_end = float("-inf")
    for start_ts, path in sorted(parts):
        s = stream_pcm16k(path)
        if s is None:
            continue
        result.parts_read += 1
        offset, chunks = s
        total = [0]

        def counting(it=chunks, total=total):
            for c in it:
                total[0] += len(c)
                yield c

        segs, result.vad = find_speech_chunks(counting(), rules)
        base = start_ts + offset
        kept = [(max(base + a, last_end), base + b) for a, b in segs if base + b > last_end]
        last_end = max(last_end, base + total[0] / TARGET_RATE)
        scans.append(_Scan(start_ts, path, base, kept))
    all_segs = sorted(seg for sc in scans for seg in sc.segs)
    result.speech_s = sum(b - a for a, b in all_segs)
    energy = result.vad == "energy"
    conf = rules.energy_vad_conf if energy else rules.speech_conf
    for start, end, speech_s in group_speech(all_segs, rules.speech_merge_s):
        if speech_s >= rules.speech_min_s - _EPS:
            details = {"speech_s": round(speech_s, 2)}
            if energy:
                details["vad"] = "energy"
            if not rules.count_speech_during_oa:
                details["provisional"] = True  # listed for HR, not counted (see VideoRules.count_speech_during_oa)
            result.events.append(ServerEvent(
                kind="speech_during_oa", start_ts=start, end_ts=end, confidence=conf,
                counted=rules.count_speech_during_oa and conf >= rules.counted_min_conf - _EPS, details=details,
                thumb_ts=[(start + end) / 2.0]))
    if embedder is not None and result.speech_s >= rules.enroll_min_s - _EPS:
        result.events += _other_voice(scans, rules, embedder, result)
        result.voice_checked = True
    logger.info("proctor audio: %d parts with audio, %d speech segments, %.0fs speech, vad %s, %d events, voice check %s",
                result.parts_read, len(all_segs), result.speech_s, result.vad, len(result.events),
                "on" if result.voice_checked else "off")
    return result


def _other_voice(scans: list[_Scan], rules: VideoRules, embedder: VoiceEmbedder, result: AudioResult) -> list[ServerEvent]:
    sensor = VoiceSensor(min_enroll_s=rules.enroll_min_s)
    by_start: dict[float, tuple[float, float]] = {}
    events: list[ServerEvent] = []
    failed = embedded = 0
    for sc in scans:
        if not sc.segs:
            continue
        windows = []
        for a, b in sc.segs:
            lo = max(0, int(round((a - sc.base) * TARGET_RATE)))
            windows.append((lo, lo + int(min(b - a, rules.max_embed_s) * TARGET_RATE)))
        s = stream_pcm16k(sc.path)
        heads = _iter_heads(s[1], windows) if s is not None else iter(())
        for (a, b), head in zip(sc.segs, heads):
            try:
                vec = embedder.embed(head, TARGET_RATE)
            except Exception:  # too short, runtime failure: this segment is lost, the rest goes on
                failed += 1
                continue
            embedded += 1
            by_start[a] = (a, b)
            for sig in sensor.add(VoiceSegment(a, b - a, SegmentKind.answer, vec)):
                sa, sb = by_start.get(sig.ts, (a, b))
                conf = rules.other_voice_conf_strong if sig.level == "cao" else rules.other_voice_conf
                details = {"level": sig.level, "similarity": round(sig.similarity, 3), "provisional": True}
                if result.vad == "energy":
                    details["vad"] = "energy"
                events.append(ServerEvent(
                    kind="other_voice", start_ts=sa, end_ts=sb, confidence=conf,
                    counted=conf >= rules.counted_min_conf - _EPS, details=details, thumb_ts=[(sa + sb) / 2.0]))
    result.enrolled = sensor.enrolled
    logger.info("proctor audio: voice sensor %s, %d segments embedded, %d failed, %d other_voice events",
                sensor.stats(), embedded, failed, len(events))
    return events
