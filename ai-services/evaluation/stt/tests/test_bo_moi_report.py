"""report_bo_moi.build: per-set tables, within-set ranking, incomplete runs, selection section. Synthetic scores only."""
import json
import re

import pytest

import report_bo_moi as rb

MODELS = ["groq-turbo", "groq-v3", "fw-phowhisper-large", "fw-whisper-v3"]
N = 40  # utterances per synthetic set


def _group(per_utt_err, *, ids=None, n_words=10, empty=0.0, false_drop=0.0, prompt_copy=None, n=None):
    """A score_run group block (raw/filt) for one set whose utterances each have `n_words` reference words."""
    ids = ids or [f"u{i}" for i in range(len(per_utt_err))]
    wer = sum(per_utt_err) / (n_words * len(per_utt_err))
    block = {"wer": wer, "wer_ci": [max(0.0, wer - 0.02), wer + 0.02], "cer": wer / 2, "ascii_acc": 0.5, "ascii_terms": 30,
             "empty": empty, "err": list(per_utt_err), "n_words": [n_words] * len(per_utt_err), "ids": ids}
    return {"raw": dict(block), "filt": {**block, "wer": wer / 2}, "false_drop": false_drop, "latency_p50": 1.5, "latency_p95": 3.0,
            "n": len(ids) if n is None else n, "prompt_copy": prompt_copy}


def _run(set_, per_utt_err, *, errors=0, n=None, billed_s=4000.0, audio_s=1000.0, **kw):
    return {"errors": errors, "requests": len(per_utt_err), "billed_s": billed_s, "audio_s": audio_s,
            f"{set_}/clean": _group(per_utt_err, n=n, **kw)}


def _errs(level, noise=0):
    """Per-utterance error counts averaging `level` out of 10 words, `noise` makes them vary (and the paired CI wide)."""
    return [min(10, max(0, level + (noise if i % 2 else -noise))) for i in range(N)]


def _facts():
    return {"utts": N, "minutes": 12.5, "ascii_tokens_kept": 30, "ascii_tokens_dropped": 70,
            "top_kept": [["docker", 5], ["api", 4]], "top_dropped": [["in", 9], ["net", 3]], "digit_token_share": 0.07}


def _new(levels_fleurs=None, levels_tech=None, *, skip=()):
    """levels = WER level (errors out of 10) per model; `skip` = (set, run) pairs left out."""
    levels_fleurs = levels_fleurs or {"groq-turbo": 3, "groq-v3": 2, "fw-phowhisper-large": 1, "fw-whisper-v3": 4}
    levels_tech = levels_tech or {"groq-turbo": 3, "groq-v3": 2, "fw-phowhisper-large": 4, "fw-whisper-v3": 1}
    sets = {"fleurs": {"facts": _facts(), "runs": {}}, "techtest": {"facts": _facts(), "runs": {}}}
    for m in MODELS:
        sets["fleurs"]["runs"][f"{m}-plain"] = _run("fleurs", _errs(levels_fleurs[m]))
        sets["techtest"]["runs"][f"{m}-plain"] = _run("techtest", _errs(levels_tech[m]))
        sets["techtest"]["runs"][f"{m}-it"] = _run("techtest", _errs(levels_tech[m] + 1), prompt_copy=2)
    for s, r in skip:
        del sets[s]["runs"][r]
    return {"sets": sets, "meta": {}}


def _old(levels=None):
    levels = levels or {"groq-turbo": 3, "groq-v3": 2, "fw-phowhisper-large": 1, "fw-whisper-v3": 4}
    runs = {}
    for m in MODELS:
        r = _run("vimedcss", _errs(levels[m]))
        r["nonspeech/clean"] = {"n": 20, "halluc_raw": 0.5, "halluc_conf": 0.2, "halluc_filt": 0.1}
        runs[f"{m}-plain"] = r
    return {"runs": runs, "facts": {"speech_utts": N, "nonspeech_clips": 20}}


def _selection(md):
    return md.split("## Chọn STT cho VoxHire")[1]


def _row(text, model):
    return next(l for l in text.splitlines() if l.startswith(f"| `{model}`"))


def _ranks(md):
    """model -> [rank of each of the 4 selection columns], None where the cell has no rank."""
    sel = _selection(md)
    out = {}
    for m in MODELS:
        cells = _row(sel, m).split("|")[2:6]
        out[m] = [int(x.group(1)) if (x := re.search(r"hạng (\d+)", c)) else None for c in cells]
    return out


def test_report_has_a_table_per_set_and_a_selection_section():
    md, _ = rb.build(_new(), _old(), "2026-01-01")
    assert "## Chọn STT cho VoxHire" in md
    for token in ("FLEURS", "vi-asr-tech-test", "CC-BY-4.0", "CC BY-NC 4.0", "`groq-turbo` / plain", "`groq-turbo` / it"):
        assert token in md
    assert md.count("| Cấu hình / chế độ |") >= 2  # one model table per set
    assert "(2026-01-01)" in md.splitlines()[0]


def test_selection_ranks_within_each_set_only():
    base, _ = rb.build(_new(), _old(), "d")
    flipped_tech = {"groq-turbo": 1, "groq-v3": 2, "fw-phowhisper-large": 3, "fw-whisper-v3": 4}
    changed, _ = rb.build(_new(levels_tech=flipped_tech), _old(), "d")
    a, b = _ranks(base), _ranks(changed)
    for m in MODELS:
        assert a[m][0] == b[m][0] and a[m][1] == b[m][1]  # ViMedCSS and FLEURS columns untouched
    assert (a["fw-whisper-v3"][2], b["fw-whisper-v3"][2]) == (1, 4)  # tech-test plain column did follow the data
    assert a["fw-phowhisper-large"][1] == 1 and a["groq-v3"][1] == 2  # FLEURS rank follows FLEURS WER


def test_incomplete_or_errored_run_is_flagged_and_not_ranked():
    new = _new()
    new["sets"]["fleurs"]["runs"]["fw-phowhisper-large-plain"] = _run("fleurs", _errs(1), errors=3)  # best WER but errored
    new["sets"]["techtest"]["runs"]["groq-v3-plain"] = _run("techtest", _errs(2)[:30])  # 30 of 40 utterances
    md, warns = rb.build(new, _old(), "d")
    assert "CHƯA ĐỦ" in md
    assert any("fw-phowhisper-large-plain" in w and "CHƯA ĐỦ" in w for w in warns)
    assert any("groq-v3-plain" in w and "CHƯA ĐỦ" in w for w in warns)
    ranks = _ranks(md)
    assert ranks["fw-phowhisper-large"][1] is None and ranks["groq-v3"][2] is None
    assert sorted(ranks[m][1] for m in MODELS if m != "fw-phowhisper-large") == [1, 2, 3]  # the others are ranked among themselves
    paired = [l for l in md.split("## So sánh ghép cặp")[1].split("\n## ")[0].splitlines() if l.startswith("| ")]
    assert not any(l.startswith("| FLEURS") and "fw-phowhisper-large" in l for l in paired)
    assert not any(l.startswith("| tech-test") and "groq-v3" in l and "it" not in l.split("|")[2] for l in paired)


def test_missing_model_shows_not_run_without_crashing():
    md, _ = rb.build(_new(skip=[("techtest", "fw-whisper-v3-plain"), ("techtest", "fw-whisper-v3-it")]), _old(), "d")
    cells = _row(_selection(md), "fw-whisper-v3").split("|")
    assert "chưa chạy" in cells[4] and "chưa chạy" in cells[5]  # tech-test plain and IT columns
    assert "hạng" in cells[3]  # FLEURS still ranked
    assert sorted(r for r in (_ranks(md)[m][2] for m in MODELS) if r) == [1, 2, 3]


def test_old_scores_none_still_builds():
    md, warns = rb.build(_new(), None, "d")
    cells = _row(_selection(md), "groq-v3").split("|")
    assert "không có dữ liệu" in cells[2]
    assert "hạng" in cells[3]
    assert any("runs/scores.json" in w for w in warns)


def test_no_new_sets_does_not_crash():
    md, warns = rb.build({"sets": {}, "meta": {}}, None, "d")
    assert "Chọn STT cho VoxHire" in md and warns


def test_paired_gap_is_clear_only_when_ci_excludes_zero():
    new = _new(levels_fleurs={"groq-turbo": 3, "groq-v3": 3, "fw-phowhisper-large": 1, "fw-whisper-v3": 5})
    # turbo and v3 identical level with different noise: a gap of nothing must not be called clear
    new["sets"]["fleurs"]["runs"]["groq-v3-plain"] = _run("fleurs", _errs(3, noise=2))
    md, _ = rb.build(new, _old(), "d")
    gaps = [l for l in _selection(md).splitlines() if l.startswith("| FLEURS")]
    assert any("chưa rõ" in l for l in gaps) and any("| rõ |" in l for l in gaps)


def test_it_minus_plain_is_compared_on_techtest():
    md, _ = rb.build(_new(), _old(), "d")
    paired = md.split("## So sánh ghép cặp")[1].split("\n## ")[0]
    assert any(l.startswith("| tech-test") and "it trừ plain" in l for l in paired.splitlines())


def test_all_required_warnings_present():
    md, _ = rb.build(_new(), _old(), "d")
    warn = md.split("## Cảnh báo")[1]
    for kw in ("cỡ mẫu", "FLEURS", "huấn luyện", "tech-test", "BY-NC", "pháp lý", "chữ số", "chỉ clean", "heuristic", "cùng nơi chạy", "chưa kiểm chứng"):
        assert kw in warn, kw
    assert "7,0%" in warn  # digit_token_share, produced by code


def test_label_noise_hint_counts_utterances_wrong_in_every_complete_plain_run():
    new = _new()
    for m in MODELS:  # make utterances u0..u4 wrong (7 of 10 words) in every plain run
        errs = [7 if i < 5 else 1 for i in range(N)]
        new["sets"]["techtest"]["runs"][f"{m}-plain"] = _run("techtest", errs)
    new["sets"]["techtest"]["runs"]["groq-v3-plain"]["errors"] = 1  # incomplete: not counted among the "every" runs
    md, _ = rb.build(new, _old(), "d")
    assert "5/40" in md.split("## Cảnh báo")[1]


def test_hand_text_has_no_digits():
    for lst in (rb.HAND_NOTES, list(rb.HAND_WARNINGS.values()), rb.SELECT_NOTES):
        assert lst and not any(ch.isdigit() for n in lst for ch in n)
    md, _ = rb.build(_new(), _old(), "d")
    prose = []
    for i, line in enumerate(md.splitlines()):
        s = line.strip()
        if s.startswith("|") or (i == 0 and s.startswith("# ")) or s.startswith("> CẢNH BÁO:") or s.startswith("Số liệu:"):
            continue  # generated: table rows, title, code-written warnings and data lines
        prose.append(s)
    offenders = [l for l in prose if any(ch.isdigit() for ch in l)]
    assert not offenders, offenders


def test_refuses_to_overwrite_existing_report(tmp_path, capsys):
    new, old = tmp_path / "new.json", tmp_path / "old.json"
    new.write_text(json.dumps(_new()))
    old.write_text(json.dumps(_old()))
    args = ["--date", "2026-01-01", "--new", str(new), "--old", str(old), "--out-dir", str(tmp_path)]
    assert rb.main(args) == 0
    out = tmp_path / "ket-qua-2026-01-01-bo-moi.md"
    assert out.exists()
    out.write_text("giữ nguyên")
    assert rb.main(args) == 1 and out.read_text() == "giữ nguyên"
    assert rb.main(args + ["--force"]) == 0 and out.read_text() != "giữ nguyên"


def test_cli_without_old_scores_file(tmp_path):
    new = tmp_path / "new.json"
    new.write_text(json.dumps(_new()))
    assert rb.main(["--date", "d", "--new", str(new), "--old", str(tmp_path / "missing.json"), "--out-dir", str(tmp_path)]) == 0


def test_cli_missing_new_scores_is_an_error(tmp_path):
    assert rb.main(["--date", "d", "--new", str(tmp_path / "nope.json"), "--out-dir", str(tmp_path)]) == 1


def test_builder_does_not_mutate_inputs():
    new, old = _new(), _old()
    before = json.dumps([new, old], sort_keys=True)
    rb.build(new, old, "d")
    assert json.dumps([new, old], sort_keys=True) == before


@pytest.mark.parametrize("bad", [{"sets": {"fleurs": {"facts": _facts(), "runs": {"groq-v3-plain": {"errors": 5, "requests": 5,
                                                                                                      "billed_s": 0.0, "audio_s": 0.0}}}}}])
def test_run_without_any_group_is_flagged_not_crashing(bad):
    md, warns = rb.build(bad, None, "d")
    assert "CHƯA ĐỦ" in md and any("groq-v3-plain" in w for w in warns)
