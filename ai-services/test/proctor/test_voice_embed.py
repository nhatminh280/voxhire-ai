"""Speaker-embedding engine for the other_voice sensor. Model-gated tests run only when PROCTOR_VOICE_MODEL points to
an existing file (the model is fetched at image build; tests never touch the network)."""
import logging
import os

import numpy as np
import pytest

from app.proctor.voice_embed import VoiceEmbedder, cosine

MODEL = os.environ.get("PROCTOR_VOICE_MODEL", "")
needs_model = pytest.mark.skipif(not (MODEL and os.path.isfile(MODEL)), reason="PROCTOR_VOICE_MODEL not set")


def _voice(rate: int, seconds: float = 3.0, f0: float = 120.0, seed: int = 0) -> np.ndarray:
    """Synthetic voiced sound (harmonics of f0 with a slow vibrato and a little noise) as int16 mono PCM."""
    t = np.arange(int(rate * seconds)) / rate
    phase = 2 * np.pi * f0 * (t + 0.004 * np.sin(2 * np.pi * 4 * t))
    sig = sum(np.sin(h * phase) / h for h in range(1, 20))
    sig = sig + 0.02 * np.random.default_rng(seed).standard_normal(len(t))
    return (sig / np.abs(sig).max() * 8000).astype(np.int16)


def test_load_missing_returns_none(tmp_path, caplog):
    with caplog.at_level(logging.INFO):
        assert VoiceEmbedder.load(str(tmp_path / "nope.onnx")) is None
    assert sum("voice" in r.getMessage().lower() for r in caplog.records) == 1


def test_load_empty_path_returns_none(caplog):
    with caplog.at_level(logging.INFO):
        assert VoiceEmbedder.load("") is None
        assert VoiceEmbedder.load(None) is None


def test_load_unloadable_returns_none(tmp_path):
    bad = tmp_path / "bad.onnx"
    bad.write_bytes(b"not an onnx file")
    assert VoiceEmbedder.load(str(bad)) is None


def test_cosine_basic():
    a = np.array([1.0, 0.0], dtype=np.float32)
    b = np.array([0.0, 1.0], dtype=np.float32)
    assert cosine(a, a) == pytest.approx(1.0)
    assert cosine(a, b) == pytest.approx(0.0)
    assert cosine(a, -a) == pytest.approx(-1.0)


def test_cosine_zero_vector_is_zero():
    assert cosine(np.zeros(3, dtype=np.float32), np.ones(3, dtype=np.float32)) == 0.0


@needs_model
def test_embed_shape_and_norm():
    emb = VoiceEmbedder.load(MODEL)
    assert emb is not None
    v = emb.embed(_voice(16000), 16000)
    assert v.dtype == np.float32 and v.ndim == 1 and v.shape[0] > 0
    assert float(np.linalg.norm(v)) == pytest.approx(1.0, abs=1e-4)
    assert cosine(v, emb.embed(_voice(16000), 16000)) == pytest.approx(1.0, abs=1e-4)  # deterministic


@needs_model
def test_resample_48k_same_vector_as_16k():
    emb = VoiceEmbedder.load(MODEL)
    assert emb is not None
    assert cosine(emb.embed(_voice(16000), 16000), emb.embed(_voice(48000), 48000)) > 0.95
    assert cosine(emb.embed(_voice(16000), 16000), emb.embed(_voice(44100), 44100)) > 0.95
