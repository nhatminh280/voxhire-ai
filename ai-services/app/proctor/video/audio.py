"""Audio side of the server-side proctor check (OA only): decode, find speech, judge the voices.

Recordings are browser webm (VP8 + Opus). The Opus track is decoded with PyAV and resampled to 16 kHz mono int16, the one
rate the speaker embedder and the VAD take. Speech is found with the Silero VAD model that the livekit silero plugin ships
(the same model and thresholds the voice worker and `evaluation/voice_check/replay.py` use), run here synchronously
window by window with onnxruntime: the plugin's stream API is async and tied to a live loop, and importing the plugin
only works on the main thread; a batch job over a file needs neither.
If Silero cannot be loaded, a plain energy VAD takes over (coarser: it hears any loud sound, so it may over-report).

Speech makes `speech_during_oa` (medium certainty: it may be a TV or the room). If enough speech is there to learn the
candidate's voice, the existing `VoiceSensor` judges each segment and the ones that sound like someone else make
`other_voice`. Audio, voice vectors and words are never logged or returned; logs carry counts and durations only.
"""
import logging
import os
import threading
from dataclasses import dataclass, field

import av
import numpy as np

from app.proctor.video.rules import ServerEvent, VideoRules
from app.proctor.voice import SegmentKind, VoiceSegment, VoiceSensor
from app.proctor.voice_embed import TARGET_RATE, VoiceEmbedder

logger = logging.getLogger(__name__)

SILERO_ON = 0.5  # (Claude chọn) = the silero plugin's activation_threshold
SILERO_OFF = 0.35  # (Claude chọn) = the plugin's default deactivation_threshold (activation - 0.15)
SILERO_WINDOW = 512  # samples per Silero window at 16 kHz (32 ms)
ENERGY_ON_DB = -38.0  # (Claude chọn) fallback VAD: a 32 ms window louder than this starts speech ...
ENERGY_OFF_DB = -45.0  # (Claude chọn) ... and one quieter than this counts as silence (as the quiet check's -45 dBFS)
MAX_EMBED_S = 6.0  # only the first part of a longer segment is embedded (= voice_tap.MAX_EMBED_S)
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


def decode_pcm16k(path: str) -> tuple[float, np.ndarray] | None:
    """(offset_s, int16 mono PCM at 16 kHz) of a recording's first audio track, or None (no file, no audio, nothing decoded).

    `offset_s` is the pts of the first audio frame: sample i is at part start + offset_s + i / 16000. A truncated or
    corrupt tail ends the decode quietly with what was read."""
    try:
        container = av.open(path)
    except (av.error.FFmpegError, OSError, ValueError) as exc:
        logger.warning("proctor audio: cannot open recording (%s)", type(exc).__name__)
        return None
    chunks: list[np.ndarray] = []
    offset: float | None = None
    try:
        if not container.streams.audio:
            return None
        resampler = av.AudioResampler(format="s16", layout="mono", rate=TARGET_RATE)
        try:
            for frame in container.decode(container.streams.audio[0]):
                if offset is None:
                    offset = max(0.0, frame.time or 0.0)
                for out in resampler.resample(frame):
                    chunks.append(out.to_ndarray().reshape(-1))
            for out in resampler.resample(None):
                chunks.append(out.to_ndarray().reshape(-1))
        except (av.error.FFmpegError, OSError, ValueError) as exc:
            logger.info("proctor audio: decode stopped early (%s)", type(exc).__name__)
    finally:
        container.close()
    if not chunks or offset is None:
        return None
    return offset, np.concatenate(chunks).astype(np.int16, copy=False)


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


def _silero_scores(pcm: np.ndarray, session) -> np.ndarray:
    """Speech probability per 32 ms window (Silero v5 ONNX: 64 samples of context + 512 new ones, a recurrent state)."""
    ctx_n = 64
    x = pcm.astype(np.float32) / 32768.0
    pad = (-len(x)) % SILERO_WINDOW
    if pad:
        x = np.concatenate([x, np.zeros(pad, np.float32)])
    context = np.zeros((1, ctx_n), np.float32)
    state = np.zeros((2, 1, 128), np.float32)
    sr = np.array(TARGET_RATE, dtype=np.int64)
    out = np.empty(len(x) // SILERO_WINDOW, dtype=np.float64)
    buf = np.zeros((1, ctx_n + SILERO_WINDOW), np.float32)
    for k, i in enumerate(range(0, len(x), SILERO_WINDOW)):
        buf[:, :ctx_n] = context
        buf[:, ctx_n:] = x[i:i + SILERO_WINDOW]
        prob, state = session.run(None, {"input": buf, "state": state, "sr": sr})
        context = buf[:, -ctx_n:].copy()
        out[k] = float(prob.item())
    return out


def _energy_scores(pcm: np.ndarray) -> np.ndarray:
    """Per-window level in dBFS (the energy VAD's score)."""
    n = len(pcm) // SILERO_WINDOW
    if n == 0:
        return np.zeros(0)
    x = pcm[: n * SILERO_WINDOW].astype(np.float64).reshape(n, SILERO_WINDOW) / 32768.0
    rms = np.sqrt((x ** 2).mean(axis=1))
    return 20.0 * np.log10(np.maximum(rms, 1e-9))


def find_speech(pcm: np.ndarray, rules: VideoRules = VideoRules()) -> list[tuple[float, float]]:
    """(start_s, end_s) of speech in 16 kHz mono int16 PCM, relative to the PCM start. Silero, else the energy VAD."""
    frame_s = SILERO_WINDOW / TARGET_RATE
    session = _silero_session()
    if session is not None:
        scores, on, off = _silero_scores(pcm, session), SILERO_ON, SILERO_OFF
    else:
        scores, on, off = _energy_scores(pcm), ENERGY_ON_DB, ENERGY_OFF_DB
    return segments_from_scores(scores, frame_s, on=on, off=off, min_silence_s=rules.vad_min_silence_s,
                                min_speech_s=rules.vad_min_speech_s)


def group_speech(segs: list[tuple[float, float]], merge_s: float) -> list[tuple[float, float, float]]:
    """Merge time-ordered segments closer than `merge_s` to each other: (start, end, speech time inside) per group."""
    groups: list[list[float]] = []
    for a, b in segs:
        if groups and a - groups[-1][1] < merge_s:
            groups[-1][1] = b
            groups[-1][2] += b - a
        else:
            groups.append([a, b, b - a])
    return [(g[0], g[1], g[2]) for g in groups]


@dataclass
class AudioResult:
    """What the OA audio check found. `speech_s` is the speech time (VAD) seen; `parts_read` counts parts with audio."""

    events: list[ServerEvent] = field(default_factory=list)
    speech_s: float = 0.0
    parts_read: int = 0
    voice_checked: bool = False


@dataclass
class _Seg:
    start_ts: float  # absolute (epoch s)
    end_ts: float
    pcm: np.ndarray  # the first MAX_EMBED_S of the segment, int16 16 kHz (memory only)


def analyze_audio(parts: list[tuple[float, str]], rules: VideoRules, embedder: VoiceEmbedder | None) -> AudioResult:
    """OA audio check over (part start, file path) pairs given in time order.

    Every part's Opus track is decoded and cut into speech segments (times = part start + audio offset + position).
    Close segments become `speech_during_oa` events of at least `speech_min_s` of speech. With an embedder and at least
    `enroll_min_s` of speech in all, each segment is embedded and judged by a `VoiceSensor` ("answer" segments, no AI
    in OA), and each signal becomes an `other_voice` event."""
    result = AudioResult()
    segs: list[_Seg] = []
    for start_ts, path in parts:
        decoded = decode_pcm16k(path)
        if decoded is None:
            continue
        result.parts_read += 1
        offset, pcm = decoded
        for a, b in find_speech(pcm, rules):
            lo = int(a * TARGET_RATE)
            keep = pcm[lo: lo + int(min(b - a, MAX_EMBED_S) * TARGET_RATE)] if embedder is not None else pcm[:0]
            segs.append(_Seg(start_ts + offset + a, start_ts + offset + b, keep.copy()))
    result.speech_s = sum(s.end_ts - s.start_ts for s in segs)
    for start, end, speech_s in group_speech([(s.start_ts, s.end_ts) for s in segs], rules.speech_merge_s):
        if speech_s >= rules.speech_min_s - _EPS:
            result.events.append(ServerEvent(
                kind="speech_during_oa", start_ts=start, end_ts=end, confidence=rules.speech_conf, counted=True,
                details={"speech_s": round(speech_s, 2)}, thumb_ts=[(start + end) / 2.0]))
    if embedder is not None and result.speech_s >= rules.enroll_min_s - _EPS:
        result.events += _other_voice(segs, rules, embedder)
        result.voice_checked = True
    logger.info("proctor audio: %d parts with audio, %d speech segments, %.0fs speech, %d events, voice check %s",
                result.parts_read, len(segs), result.speech_s, len(result.events),
                "on" if result.voice_checked else "off")
    return result


def _other_voice(segs: list[_Seg], rules: VideoRules, embedder: VoiceEmbedder) -> list[ServerEvent]:
    sensor = VoiceSensor(min_enroll_s=rules.enroll_min_s)
    by_start: dict[float, _Seg] = {}
    events: list[ServerEvent] = []
    failed = 0
    for s in segs:
        try:
            vec = embedder.embed(s.pcm, TARGET_RATE)
        except Exception:  # too short, runtime failure: this segment is lost, the rest goes on
            failed += 1
            continue
        by_start[s.start_ts] = s
        for sig in sensor.add(VoiceSegment(s.start_ts, s.end_ts - s.start_ts, SegmentKind.answer, vec)):
            seg = by_start.get(sig.ts, s)
            strong = sig.level == "cao"
            events.append(ServerEvent(
                kind="other_voice", start_ts=seg.start_ts, end_ts=seg.end_ts,
                confidence=rules.other_voice_conf_strong if strong else rules.other_voice_conf, counted=True,
                details={"level": sig.level, "similarity": round(sig.similarity, 3)},
                thumb_ts=[(seg.start_ts + seg.end_ts) / 2.0]))
    logger.info("proctor audio: voice sensor %s, %d segments embedded, %d failed, %d other_voice events",
                sensor.stats(), len(by_start), failed, len(events))
    return events
