"""Each live segment: plain vs the session's vocabulary prompt (as DualPromptSTT sends it). Groq whisper-large-v3."""
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path.home() / "Desktop/VoxHire/ai-services"))
sys.path.insert(0, str(Path(__file__).parent))
from app.asr_fix.prompt import build_whisper_prompt  # noqa: E402
import diag  # noqa: E402  (re-runs nothing at import? it does: guard below)

terms = json.load(open(Path(__file__).parent / "vocab.json"))["terms"]
prompt = build_whisper_prompt(terms, "natural")
print("prompt:", prompt)
for a, ref in diag.REF.items():
    plain = [diag.stt(p) for p in diag.GROUPS[a]]
    prompted = [diag.transcribe(diag.BASE, diag.KEY, diag.MODEL, p, prompt)[0].get("text", "").strip() for p in diag.GROUPS[a]]
    for name, parts in (("plain", plain), ("prompted", prompted)):
        print(f"{a} {name:<9} {diag.score(ref, ' '.join(parts))}")
        for t in parts:
            print("     |", t)
