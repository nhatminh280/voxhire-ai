"""The bot's audio clips: Vietnamese speech from the stack's TTS (tts-vi) and noise made in code.

All clips are 48 kHz mono int16 WAVs cached in ``clips/`` (git-ignored). ``TEXTS`` is the source text of
each spoken clip: the scorer compares it with the transcript by word recall, so the expectation never
needs the candidate's words in a log or a report.
"""
from __future__ import annotations

import io
import pathlib
import wave

import httpx
import numpy as np

HERE = pathlib.Path(__file__).resolve().parent
CLIP_DIR = HERE / "clips"
TTS_URL = "http://localhost:8881/v1/audio/speech"
SR = 48000

TEXTS: dict[str, str] = {
    "long": "Dạ vâng, em từng làm một dự án RAG, dùng vector database để lưu embedding "
            "rồi truy xuất đoạn văn liên quan cho mô hình ngôn ngữ.",
    "s4a": "Dạ em thường chia tài liệu thành các đoạn nhỏ khoảng năm trăm token,",
    "s4b": "sau đó em tính embedding và lưu vào cơ sở dữ liệu vector để tìm kiếm.",
    "s5": "Qdrant là gì ạ?",
    "s8": "Dạ có ạ.",
    "s9a": "Dạ em nghĩ là trước tiên mình cần đánh giá chất lượng truy xuất,",
    "s9b": "bằng cách đo độ chính xác của các đoạn văn được trả về.",
    "s10a": "Dạ em muốn hỏi là nhóm mình hiện đang làm việc theo mô hình",
    "s10b": "nào ạ, làm tại văn phòng hay làm từ xa ạ?",
    "s10end": "Dạ em không còn câu hỏi nữa ạ.",
}


def _synth(text: str) -> np.ndarray:
    r = httpx.post(TTS_URL, json={"input": text, "response_format": "wav", "speed": 1.0}, timeout=60)
    r.raise_for_status()
    with wave.open(io.BytesIO(r.content)) as w:
        sr, ch, n = w.getframerate(), w.getnchannels(), w.getnframes()
        x = np.frombuffer(w.readframes(n), dtype=np.int16).astype(np.float32)
    if ch > 1:
        x = x.reshape(-1, ch).mean(1)
    t_old = np.arange(len(x)) / sr
    t_new = np.arange(int(len(x) * SR / sr)) / SR
    return np.interp(t_new, t_old, x).astype(np.int16)


def noise_knock(seed: int = 7) -> np.ndarray:
    """~0.3 s desk knock: three decaying low-pitched clicks (not speech-like)."""
    rng = np.random.default_rng(seed)
    out = np.zeros(int(0.3 * SR), dtype=np.float32)
    for at in (0.0, 0.1, 0.2):
        n = int(0.05 * SR)
        t = np.arange(n) / SR
        click = np.sin(2 * np.pi * 900 * t) * np.exp(-t * 90) + 0.3 * rng.standard_normal(n) * np.exp(-t * 120)
        i = int(at * SR)
        out[i:i + n] += click.astype(np.float32)
    return (out / max(1e-6, float(np.abs(out).max())) * 9000).astype(np.int16)


def noise_burst(seed: int = 11) -> np.ndarray:
    """~0.3 s white-noise burst with a short attack and release (a cough-length transient)."""
    rng = np.random.default_rng(seed)
    n = int(0.3 * SR)
    env = np.minimum(1.0, np.minimum(np.arange(n), n - np.arange(n)) / (0.03 * SR))
    return (rng.standard_normal(n) * env * 5000).astype(np.int16)


def save(name: str, x: np.ndarray) -> None:
    CLIP_DIR.mkdir(exist_ok=True)
    with wave.open(str(CLIP_DIR / f"{name}.wav"), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(x.tobytes())


def load(name: str) -> np.ndarray:
    path = CLIP_DIR / f"{name}.wav"
    with wave.open(str(path)) as w:
        assert w.getframerate() == SR and w.getnchannels() == 1
        return np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).copy()


def ensure_all() -> dict[str, float]:
    """Make every missing clip; returns each clip's length in seconds."""
    for name, text in TEXTS.items():
        if not (CLIP_DIR / f"{name}.wav").exists():
            save(name, _synth(text))
    for name, fn in (("knock", noise_knock), ("burst", noise_burst)):
        if not (CLIP_DIR / f"{name}.wav").exists():
            save(name, fn())
    return {p.stem: round(len(load(p.stem)) / SR, 2) for p in sorted(CLIP_DIR.glob("*.wav"))}


if __name__ == "__main__":
    for k, v in ensure_all().items():
        print(k, f"{v}s")
