"""Kiểm nhanh mô hình nhúng giọng nói: in cosine giữa vector của hai file wav (chỉ in số, không in vector).

Dùng: python evaluation/voice_check/sanity.py --model <voice_embed.onnx> --wav-a <a.wav> --wav-b <b.wav>
Chạy từ ai-services/ (cần `app` trên đường dẫn). wav: PCM 16-bit; nhiều kênh thì lấy kênh đầu.
"""
import argparse
import sys
import wave
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app.proctor.voice_embed import VoiceEmbedder, cosine  # noqa: E402


def read_wav(path: str) -> tuple[np.ndarray, int]:
    """Đọc wav PCM 16-bit, trả (mẫu mono int16, tần số lấy mẫu)."""
    with wave.open(path, "rb") as w:
        if w.getsampwidth() != 2:
            raise SystemExit(f"{path}: need 16-bit PCM")
        data = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)
        return data.reshape(-1, w.getnchannels())[:, 0], w.getframerate()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--model", required=True)
    ap.add_argument("--wav-a", required=True)
    ap.add_argument("--wav-b", required=True)
    args = ap.parse_args(argv)
    embedder = VoiceEmbedder.load(args.model)
    if embedder is None:
        print("model not loaded", file=sys.stderr)
        return 1
    (pa, ra), (pb, rb) = read_wav(args.wav_a), read_wav(args.wav_b)
    print(f"{cosine(embedder.embed(pa, ra), embedder.embed(pb, rb)):.4f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
