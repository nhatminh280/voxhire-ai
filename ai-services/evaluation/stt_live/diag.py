"""Compare the same sentences: Gradio recording vs live LiveKit segments vs live segments joined. Groq plain, no prompt."""
import json
import os
import sys
import wave
from pathlib import Path

import numpy as np

ASR = Path.home() / "Desktop/VoxHire/ai-services/evaluation/asr_fix"
sys.path.insert(0, str(ASR))
from metrics import normalize, word_errors  # noqa: E402
from stt_call import transcribe  # noqa: E402

OUT = Path(__file__).parent
LIVE = Path("/tmp/v2check/audio")
KIT = {json.loads(l)["id"]: json.loads(l)["text"] for l in open(ASR / "kit/cau-ghi-am.jsonl")}
REF = {"A1": KIT["s01"] + " " + KIT["s02"], "A2": KIT["s05"], "A3": KIT["l01"]}
segs = sorted(LIVE.glob("*.wav"))
GROUPS = {"A1": segs[0:4], "A2": segs[4:6], "A3": segs[7:10]}
GRADIO = {"A1": ["s01", "s02"], "A2": ["s05"], "A3": ["l01"]}
BASE, KEY, MODEL = os.environ["STT_VI_BASE_URL"], os.environ["STT_VI_API_KEY"], "whisper-large-v3"


def read(p):
    with wave.open(str(p)) as w:
        sr, ch, n = w.getframerate(), w.getnchannels(), w.getnframes()
        x = np.frombuffer(w.readframes(n), dtype=np.int16).astype(np.float32) / 32768
    return sr, (x.reshape(-1, ch).mean(1) if ch > 1 else x)


def stats(p):
    sr, x = read(p)
    peak = 20 * np.log10(np.abs(x).max() + 1e-9)
    rms = 20 * np.log10(np.sqrt((x ** 2).mean()) + 1e-9)
    frames = x[: len(x) // 400 * 400].reshape(-1, 400)
    fr = 20 * np.log10(np.sqrt((frames ** 2).mean(1)) + 1e-9)
    noise = np.percentile(fr, 10)  # quietest 10 % of 25 ms frames at 16k (approx): noise floor
    spec = np.abs(np.fft.rfft(x)) ** 2
    f = np.fft.rfftfreq(len(x), 1 / sr)
    hi4 = spec[f > 4000].sum() / spec.sum()
    clip = float((np.abs(x) > 0.99).mean() * 100)
    return dict(sr=sr, dur=round(len(x) / sr, 2), peak=round(peak, 1), rms=round(rms, 1), noise=round(noise, 1),
                snr=round(rms - noise, 1), hi4k=round(hi4 * 100, 2), clip_pct=round(clip, 3))


def join(paths, out):
    parts, sr0 = [], None
    for p in paths:
        sr, x = read(p)
        sr0 = sr0 or sr
        assert sr == sr0
        parts += [x, np.zeros(int(0.3 * sr))]
    y = (np.concatenate(parts) * 32767).astype(np.int16)
    with wave.open(str(out), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(sr0); w.writeframes(y.tobytes())
    return out


def stt(p):
    data, _, _ = transcribe(BASE, KEY, MODEL, p, None)
    return data.get("text", "").strip()


def score(ref, hyp):
    e = word_errors(normalize(ref), normalize(hyp))
    out = {k: e[k] for k in ("S", "D", "I", "N")}
    out["WER"] = round((e["S"] + e["D"] + e["I"]) / e["N"] * 100, 1)
    return out


def main():
    rows = []
    print("== audio levels (dBFS) ==")
    for a in REF:
        for sid in GRADIO[a]:
            print("gradio", sid, stats(ASR / f"data/nguoi1/nguoi1_{sid}.wav"))
        for p in GROUPS[a]:
            print("live  ", a, p.name[-8:], stats(p))
    print("\n== Groq whisper-large-v3, no prompt, temperature 0 ==")
    for a, ref in REF.items():
        g_hyp = " ".join(stt(ASR / f"data/nguoi1/nguoi1_{sid}.wav") for sid in GRADIO[a])
        seg_hyp = " ".join(stt(p) for p in GROUPS[a])
        joined = join(GROUPS[a], OUT / f"live_{a}_joined.wav")
        j_hyp = stt(joined)
        for name, hyp in (("gradio (whole sentence)", g_hyp), ("live segments one by one", seg_hyp), ("live segments joined", j_hyp)):
            e = score(ref, hyp)
            rows.append(dict(answer=a, source=name, **e, hyp=hyp))
            print(f"{a} {name:<26} {e}\n    {hyp}")
    json.dump(rows, open(OUT / "results.json", "w"), ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main()
