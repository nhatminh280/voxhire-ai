"""The whole-turn buffer as opus, encoded while the candidate speaks, so nothing is left to encode at the segment's end.

The whole-turn request must be done within ~0.95 s of VAD END (LiveKit backdates the end of speech by the VAD's 0.55 s
of silence and commits 1.5 s after it). Measured on Groq whisper-large-v3 (20/11, evaluation/stt_live/latency_*.py): a
prompted ogg/opus 32 kbit/s upload fits that far more often than wav (answers of 10 s or more: 69-92% vs 7-15%) with
the same WER and term hits. libopus at its default complexity: complexity 0 at 16 kHz lost terms.

Before the turn opens only the last ``PRE_ROLL_S`` of raw frames is kept (the lead-in the VAD may have clipped); at the
turn's first START a fresh encoder takes them, then every frame pushed while the turn is open. ``ogg_bytes()`` muxes
the packets so far into a new in-memory ogg file without flushing the live encoder: it can be taken at every END
while the turn keeps growing (the last < 20 ms the encoder still holds is silence after the END).

The report STT's upload of a turn (``join_turn_audio``) is the same opus, made from the audio of the turn's own
segments joined with a short silence (measured on m-stt5b, 21/11: AssemblyAI 12.5-13.1% WER, 30/34 terms).
"""
import io
from collections import deque
from fractions import Fraction

import av
import numpy as np
from livekit import rtc

PRE_ROLL_S = 1.0  # audio kept before the turn's first START_OF_SPEECH (lead-in the VAD may have clipped)
BIT_RATE = 32000  # bit/s, mono
_OPUS_RATES = (8000, 12000, 16000, 24000, 48000)  # what libopus takes; any other rate is resampled to 48 kHz
JOIN_GAP_S = 0.3  # silence between two segments of a joined turn (the gap measured on m-stt5b)
_PIECE_S = 0.02  # a joined turn reaches the encoder in pieces of this length, as live frames do
_EPS = 1e-6


class OpusTurnAudio:
    """One candidate turn's audio: raw pre-roll while closed, opus packets (libopus, voip, 32 kbit/s, mono) once open."""

    def __init__(self) -> None:
        self._recent: deque[rtc.AudioFrame] = deque()  # the last PRE_ROLL_S pushed: pre-roll, and discard's lead-in
        self._recent_s = 0.0
        self._open = False
        self._codec: av.AudioCodecContext | None = None  # the live encoder of the open turn (made at its first frame)
        self._rate = 0
        self._resampler: av.AudioResampler | None = None
        self._resampler_in = 0  # the input rate the resampler was made for
        self._pts = 0  # samples fed to the encoder (at its rate)
        self._packets: list[tuple[bytes, int, int]] = []  # (data, pts, duration) of every packet emitted so far
        self._encoded_s = 0.0

    @property
    def audio_s(self) -> float:
        """Seconds kept: the pre-roll while closed, everything fed to the encoder while open."""
        return self._encoded_s if self._open else self._recent_s

    @property
    def is_open(self) -> bool:
        return self._open

    def push(self, frame: rtc.AudioFrame) -> None:
        """One frame of the candidate stream (any size, rate or channel count); encoded at once while the turn is open."""
        self._remember(frame)
        if self._open:
            self._encode(frame)

    def open(self) -> None:
        """The turn's first START: a fresh encoder takes the pre-roll. A later START in the same turn changes nothing."""
        if self._open:
            return
        self._open = True
        for frame in self._recent:
            self._encode(frame)

    def ogg_bytes(self) -> bytes:
        """An ogg/opus file of every packet emitted so far (``b""`` before any); the live encoder goes on untouched."""
        if not self._packets:
            return b""
        buf = io.BytesIO()
        time_base = Fraction(1, self._rate)
        with av.open(buf, "w", format="ogg") as container:
            stream = container.add_stream("libopus", rate=self._rate)
            stream.codec_context.layout = "mono"
            stream.codec_context.format = "s16"
            stream.codec_context.extradata = self._codec.extradata  # the OpusHead of the live encoder
            stream.time_base = time_base
            for data, pts, duration in self._packets:  # a muxed packet is consumed: build each one again
                packet = av.Packet(data)
                packet.pts = packet.dts = pts
                packet.duration = duration
                packet.time_base = time_base
                packet.stream = stream
                container.mux(packet)
        return buf.getvalue()

    def reset(self) -> None:
        """Drop everything: closed, empty, no encoder."""
        self._recent.clear()
        self._recent_s = 0.0
        self._close()

    def discard(self) -> None:
        """Forget the turn but keep its last ``PRE_ROLL_S`` as the next one's lead-in, as if it had never opened."""
        self._close()

    def _close(self) -> None:
        self._open = False
        self._codec = None
        self._resampler = None
        self._rate = self._resampler_in = self._pts = 0
        self._packets = []
        self._encoded_s = 0.0

    def _remember(self, frame: rtc.AudioFrame) -> None:
        self._recent.append(frame)
        self._recent_s += frame.samples_per_channel / frame.sample_rate
        while self._recent and self._recent_s > PRE_ROLL_S + _EPS:
            old = self._recent.popleft()
            self._recent_s -= old.samples_per_channel / old.sample_rate
        if not self._recent:
            self._recent_s = 0.0

    def _encode(self, frame: rtc.AudioFrame) -> None:
        if self._codec is None:
            self._start(frame.sample_rate)
        pcm = np.frombuffer(frame.data, dtype=np.int16)
        if frame.num_channels > 1:  # mono: the channels' mean
            pcm = pcm.reshape(-1, frame.num_channels).mean(axis=1).astype(np.int16)
        av_frame = av.AudioFrame.from_ndarray(pcm.reshape(1, -1), format="s16", layout="mono")
        av_frame.sample_rate = frame.sample_rate
        frames = [av_frame]
        if frame.sample_rate != self._rate:
            if self._resampler is None or self._resampler_in != frame.sample_rate:
                self._resampler = av.AudioResampler(format="s16", layout="mono", rate=self._rate)
                self._resampler_in = frame.sample_rate
            frames = self._resampler.resample(av_frame)
        for out in frames:
            out.pts, out.time_base = self._pts, Fraction(1, self._rate)
            self._pts += out.samples
            for packet in self._codec.encode(out):
                self._packets.append((bytes(packet), packet.pts, packet.duration))
        self._encoded_s += frame.samples_per_channel / frame.sample_rate

    def _start(self, rate: int) -> None:
        """The live encoder, at the first frame's rate when libopus takes it, else 48 kHz. Default complexity."""
        self._rate = rate if rate in _OPUS_RATES else 48000
        codec = av.CodecContext.create("libopus", "w")
        codec.sample_rate = self._rate
        codec.layout = "mono"
        codec.format = "s16"
        codec.bit_rate = BIT_RATE
        codec.options = {"application": "voip"}
        codec.open()
        self._codec = codec


def join_turn_audio(frames: list[rtc.AudioFrame], gap_s: float = JOIN_GAP_S) -> bytes:
    """One ogg/opus file of ``frames`` (a turn's segments) in order, ``gap_s`` of silence between two (at the rate of
    the frame before it); ``b""`` for none. Encoding takes CPU time: off the event loop (the report STT's thread)."""
    if not frames:
        return b""
    audio = OpusTurnAudio()
    audio.open()
    for k, frame in enumerate(frames):
        if k:
            rate = frames[k - 1].sample_rate
            n = round(rate * gap_s)
            _push_pieces(audio, rtc.AudioFrame(data=bytes(n * 2), sample_rate=rate, num_channels=1,
                                               samples_per_channel=n))
        _push_pieces(audio, frame)
    return audio.ogg_bytes()


def _push_pieces(audio: OpusTurnAudio, frame: rtc.AudioFrame) -> None:
    ch = frame.num_channels
    step = max(1, round(frame.sample_rate * _PIECE_S))
    pcm = np.frombuffer(frame.data, dtype=np.int16)
    for i in range(0, frame.samples_per_channel, step):
        piece = pcm[i * ch:(i + step) * ch]
        audio.push(rtc.AudioFrame(data=piece.tobytes(), sample_rate=frame.sample_rate, num_channels=ch,
                                  samples_per_channel=len(piece) // ch))
