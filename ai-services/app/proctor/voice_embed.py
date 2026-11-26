"""Speaker-embedding engine for the other_voice sensor (biometric data: vectors stay in memory, are never logged).

`VoiceEmbedder` turns int16 mono PCM into an L2-normalised speaker vector with a WeSpeaker ResNet34 ONNX model
(fetched at image build by scripts/fetch_voice_model.py; see that file for name, license and sha256). Features follow
the WeSpeaker recipe: 80-bin Kaldi fbank, 25 ms / 10 ms, Hamming window, no dither, samples in int16 range
(the model's `normalize_samples` metadata is 0), mean-normalised over time.

Missing, empty or unloadable model -> `load` returns None after one INFO line and the sensor stays off.
"""
import logging
import os
import threading

import numpy as np

logger = logging.getLogger(__name__)

TARGET_RATE = 16000
NUM_MEL_BINS = 80
_MIN_SAMPLES = 400  # one 25 ms frame; shorter input has no fbank frame at all


def cosine(a: np.ndarray, b: np.ndarray) -> float:
    """Cosine similarity of two vectors; 0.0 when either has no length."""
    na, nb = float(np.linalg.norm(a)), float(np.linalg.norm(b))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return float(np.dot(a, b) / (na * nb))


def _resample(x: np.ndarray, src: int, dst: int) -> np.ndarray:
    """Low-pass (when downsampling) with a windowed-sinc FIR, then linear interpolation; float32 in, float32 out."""
    if src == dst:
        return x
    if src > dst:
        cutoff = 0.45 * dst / src  # fraction of the source rate; a little below the target Nyquist
        taps = int(max(2 * (src // dst), 1) * 16) | 1
        n = np.arange(taps) - taps // 2
        h = 2 * cutoff * np.sinc(2 * cutoff * n) * np.kaiser(taps, 8.0)
        x = np.convolve(x, h / h.sum(), mode="same").astype(np.float32)
    n_out = int(len(x) * dst / src)
    pos = np.arange(n_out) * (src / dst)
    return np.interp(pos, np.arange(len(x)), x).astype(np.float32)


class VoiceEmbedder:
    """ONNX speaker-embedding model. One caller at a time (a lock serialises concurrent callers)."""

    def __init__(self, session) -> None:
        self._session = session
        self._input = session.get_inputs()[0].name
        self._lock = threading.Lock()

    @classmethod
    def load(cls, path: str | None) -> "VoiceEmbedder | None":
        """Load the model, or return None (one INFO line) when the path is empty, missing or unloadable."""
        if not path:
            logger.info("voice check: no model path set, other_voice sensor off")
            return None
        if not os.path.isfile(path):
            logger.info("voice check: model file not found, other_voice sensor off")
            return None
        try:
            import onnxruntime as ort

            opts = ort.SessionOptions()
            opts.intra_op_num_threads = 1
            opts.inter_op_num_threads = 1
            session = ort.InferenceSession(path, sess_options=opts, providers=["CPUExecutionProvider"])
            embedder = cls(session)
            noise = np.random.default_rng(0).integers(-300, 300, TARGET_RATE, dtype=np.int16)  # not silence: constant
            embedder.embed(noise, TARGET_RATE)  # input could give a zero vector; fail now, not mid-session
            return embedder
        except Exception as exc:  # corrupt file, missing runtime or fbank library: sensor off, session unchanged
            logger.info("voice check: model unusable (%s), other_voice sensor off", type(exc).__name__)
            return None

    def _features(self, wave: np.ndarray) -> np.ndarray:
        import kaldi_native_fbank as knf

        opts = knf.FbankOptions()
        opts.frame_opts.samp_freq = TARGET_RATE
        opts.frame_opts.dither = 0.0
        opts.frame_opts.window_type = "hamming"
        opts.frame_opts.snip_edges = True
        opts.mel_opts.num_bins = NUM_MEL_BINS
        opts.energy_floor = 0.0
        fbank = knf.OnlineFbank(opts)
        fbank.accept_waveform(TARGET_RATE, np.ascontiguousarray(wave, dtype=np.float32))
        fbank.input_finished()
        frames = fbank.num_frames_ready
        if frames == 0:
            raise ValueError("audio too short for one frame")
        feats = np.stack([fbank.get_frame(i) for i in range(frames)]).astype(np.float32)
        return feats - feats.mean(axis=0, keepdims=True)

    def embed(self, pcm: np.ndarray, sample_rate: int) -> np.ndarray:
        """int16 mono PCM at `sample_rate` -> L2-normalised float32 vector.

        Raises on unusable input (TypeError for a non-int16 array, ValueError for audio shorter than one 25 ms frame or
        a degenerate result) and on any runtime failure of the model or feature library. Callers must catch
        `Exception` and drop the check; none of these may reach the interview.
        """
        pcm = np.asarray(pcm)
        if pcm.dtype != np.int16:
            raise TypeError(f"embed needs int16 PCM, got {pcm.dtype}")  # float [-1, 1] would sit at the log floor
        wave = pcm.astype(np.float32).reshape(-1)  # keep the int16 scale: the model expects it
        if sample_rate != TARGET_RATE:
            wave = _resample(wave, int(sample_rate), TARGET_RATE)
        if len(wave) < _MIN_SAMPLES:
            raise ValueError("audio too short")
        feats = self._features(wave)[None]
        with self._lock:
            out = self._session.run(None, {self._input: feats})[0]
        vec = np.asarray(out, dtype=np.float32).reshape(-1)
        norm = float(np.linalg.norm(vec))
        if not np.isfinite(norm) or norm == 0.0:
            raise ValueError("degenerate embedding")
        return (vec / norm).astype(np.float32)
