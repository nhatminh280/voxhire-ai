"""Tests for scoring, the hallucination filter, cost and secrets hygiene."""
import json
import re
from pathlib import Path

import pytest

import run_groq
import score

STT_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = STT_DIR.parents[2]


def seg(text, nsp=0.0, alp=-0.3, cr=1.2):
    return {"text": text, "no_speech_prob": nsp, "avg_logprob": alp, "compression_ratio": cr}


def test_wer_on_known_pair():
    # 1 deletion out of 4 reference words
    assert score.wer(["xin chào các bạn"], ["xin chào bạn"]) == pytest.approx(0.25)
    # tone marks matter: ma != mà
    assert score.wer(["mà"], ["ma"]) == pytest.approx(1.0)
    # empty hypothesis = everything deleted
    assert score.wer(["a b"], [""]) == pytest.approx(1.0)
    # corpus level: (1 + 0) / (4 + 2)
    assert score.wer(["a b c d", "e f"], ["a b c", "e f"]) == pytest.approx(1 / 6)


def test_cer_known_pair():
    assert score.cer(["abcd"], ["abxd"]) == pytest.approx(0.25)


def test_filter_drops_blocklisted():
    segs = [seg("Hãy subscribe cho kênh Ghiền Mì Gõ để không bỏ lỡ những video hấp dẫn")]
    assert score.apply_filter(segs, 5.0) == ""
    segs = [seg("Cảm ơn các bạn đã theo dõi!")]
    assert score.apply_filter(segs, 5.0) == ""


def test_filter_drops_low_confidence_and_repetition():
    # no_speech_prob > 0.6 AND avg_logprob < -1.0 -> dropped
    assert score.apply_filter([seg("ừ", nsp=0.8, alp=-1.5)], 5.0) == ""
    # only one of the two conditions -> kept
    assert score.apply_filter([seg("ừ ừ", nsp=0.8, alp=-0.5)], 5.0) == "ừ ừ"
    assert score.apply_filter([seg("ừ ừ", nsp=0.1, alp=-1.5)], 5.0) == "ừ ừ"
    # compression ratio alone drops
    assert score.apply_filter([seg("la la la la", cr=3.0)], 5.0) == ""


def test_filter_keeps_normal_speech():
    segs = [seg("Tôi đã dùng FastAPI hai năm."), seg("Sau đó chuyển sang Django.")]
    assert score.apply_filter(segs, 6.0) == "Tôi đã dùng FastAPI hai năm. Sau đó chuyển sang Django."


def test_filter_one_syllable_on_short_audio():
    assert score.apply_filter([seg("Dạ")], 0.4) == ""
    assert score.apply_filter([seg("Dạ")], 1.0) == "Dạ"
    assert score.apply_filter([seg("Dạ vâng")], 0.4) == "Dạ vâng"


def test_filter_partial_segments():
    segs = [seg("Xin chào các bạn."), seg("Hẹn gặp lại các bạn trong video tiếp theo")]
    assert score.apply_filter(segs, 8.0) == "Xin chào các bạn."


def test_cs_stats_term_accuracy_and_cs_wer():
    ref = "chức năng của methionin giúp cơ thể"
    st = score.cs_stats(ref, "chức năng của metionin giúp cơ thể", ["methionin"])
    assert st["terms"] == 1 and st["terms_hit"] == 0
    assert st["cs_tokens"] == 1 and st["cs_errors"] == 1
    st = score.cs_stats(ref, "Chức năng của Methionin, giúp cơ thể.", ["methionin"])
    assert st["terms_hit"] == 1 and st["cs_errors"] == 0
    # multi-word term, one word wrong
    st = score.cs_stats("gặp otto heinrich warburg hôm nay", "gặp otto heinrich vao bơ hôm nay", ["Otto Heinrich Warburg"])
    assert st["cs_tokens"] == 3 and st["cs_errors"] == 1 and st["terms_hit"] == 0


def test_vocab_prompt_fits_budget():
    terms = [f"term{i}" for i in range(200)]
    prompt, used = run_groq.build_vocab_prompt(terms, budget=50, count_tokens=lambda s: len(s.split()))
    assert len(prompt.split()) <= 50
    assert used and used[0] == "term0"
    assert all(t in prompt for t in used)


def test_fixed_it_prompt_within_limit():
    assert len(run_groq.IT_PROMPT) < 300  # chars; ~45 tokens measured, limit 224


def test_cost_uses_ten_second_minimum():
    # two 3 s clips are billed as 20 s, one 30 s clip as 30 s
    assert run_groq.billed_seconds([3.0, 3.0, 30.0]) == pytest.approx(50.0)
    assert run_groq.cost_usd(3600.0, 0.04) == pytest.approx(0.04)


def test_record_has_no_secrets():
    secret = "gsk_THIS_IS_A_FAKE_KEY_123"
    resp = {"text": "xin chào", "segments": [{"start": 0, "end": 1, "text": "xin chào", "no_speech_prob": 0.1,
                                              "avg_logprob": -0.2, "compression_ratio": 1.1, "tokens": [1, 2]}]}
    rec = run_groq.make_record({"id": "x", "set": "vimedcss", "cond": "clean", "duration_s": 1.0, "prompt_kind": None},
                               "groq-turbo", "plain", resp, 0.5, 0)
    assert secret not in json.dumps(rec)
    assert set(rec["segments"][0]) == {"start", "end", "text", "no_speech_prob", "avg_logprob", "compression_ratio"}


def _secret_values():
    """Secret values from the repo-root .env (never printed)."""
    env = REPO_ROOT / ".env"
    vals = []
    if env.exists():
        for line in env.read_text().splitlines():
            if "=" in line and re.search(r"(KEY|TOKEN|SECRET)", line.split("=", 1)[0]):
                v = line.split("=", 1)[1].strip().strip('"').strip("'")
                if len(v) >= 8:
                    vals.append(v)
    return vals


def test_runs_contain_no_secrets():
    secrets = _secret_values()
    targets = list((STT_DIR / "runs").glob("*")) + list((REPO_ROOT / "ai-services/__document__/stt-benchmark").glob("*.md"))
    targets += [p for p in STT_DIR.glob("*.py")]
    for p in targets:
        if p.is_file():
            body = p.read_text(errors="ignore")
            for s in secrets:
                assert s not in body, f"secret value found in {p.name}"
            assert not re.search(r"gsk_[A-Za-z0-9]{10,}", body), f"Groq-style key in {p.name}"


def test_filter_handles_null_segment_fields():
    # Groq can return null for these fields; the filter must not raise
    s = {"text": "xin chào", "no_speech_prob": None, "avg_logprob": None, "compression_ratio": None}
    assert score.apply_filter([s], 5.0) == "xin chào"


def test_report_notes_have_no_digits():
    import report
    assert not any(ch.isdigit() for n in report.HAND_NOTES for ch in n)


def test_report_warns_when_ids_differ():
    import report
    p = STT_DIR / "runs" / "scores.json"
    if not p.exists():
        pytest.skip("no runs/scores.json")
    sc = json.loads(p.read_text())
    sc["runs"]["groq-turbo-vocab"]["vimedcss/clean"]["raw"]["ids"] = ["other"] * len(
        sc["runs"]["groq-turbo-vocab"]["vimedcss/clean"]["raw"]["ids"])
    md, warnings = report.build(sc, "2026-11-02")
    assert warnings and "CẢNH BÁO" in md
