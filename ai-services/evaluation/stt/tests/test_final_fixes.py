"""Final-review fixes: false-drop split, confidence-only filter, term false positives, vocabnat, partial runs,
id-aligned paired deltas, run dates and honest labels."""
import json
import re
from datetime import date
from pathlib import Path

import pytest

import prepare
import report
import run_azure
import run_groq
import score
from test_report_merge import CONDS, SPANS, TEXTS, _build, _manifest, _rec, _run, _write, runs_dir  # noqa: F401

STT_DIR = Path(__file__).resolve().parents[1]


def seg(text, nsp=0.0, alp=-0.3, cr=1.2):
    return {"start": 0, "end": 1, "text": text, "no_speech_prob": nsp, "avg_logprob": alp, "compression_ratio": cr}


def mk(ref_id, segs, set_="vimedcss", cond="clean"):
    did = ref_id if cond == "clean" else f"{ref_id}__{cond}"
    return {"id": did, "ref_id": ref_id, "set": set_, "cond": cond, "duration_s": 4.0,
            "text": " ".join(s["text"] for s in segs), "segments": segs, "latency_s": 1.0, "retries_429": 0}


REFS = {
    "vimedcss-0": {"id": "vimedcss-0", "set": "vimedcss", "text": "tôi dùng docker hai năm", "en_spans": ["docker"]},
    "vimedcss-1": {"id": "vimedcss-1", "set": "vimedcss", "text": "bệnh nhân bị glaucoma nặng", "en_spans": ["glaucoma"]},
    "vimedcss-2": {"id": "vimedcss-2", "set": "vimedcss", "text": "xin chào các bạn", "en_spans": []},
    "nonspeech-0": {"id": "nonspeech-0", "set": "nonspeech", "kind": "musan_noise"},
    "nonspeech-1": {"id": "nonspeech-1", "set": "nonspeech", "kind": "musan_noise"},
}


# ---------- 1. false drop: hallucination caught vs real speech cut ----------

def test_false_drop_is_split_by_raw_utterance_wer():
    recs = [
        mk("vimedcss-0", [seg("Cảm ơn các bạn đã theo dõi")]),                   # wiped, raw WER > 0.5: hallucination
        mk("vimedcss-1", [seg("bệnh nhân bị glaucoma nặng", cr=3.0)]),           # wiped, raw WER 0: real speech cut
        mk("vimedcss-2", [seg("xin chào các bạn")]),                              # kept
    ]
    res = score.score_run(recs, REFS, set())["vimedcss/clean"]
    assert res["false_drop"] == pytest.approx(2 / 3)
    assert res["false_drop_halluc"] == 1 and res["false_drop_good"] == 1
    assert res["false_drop_halluc_ref_ids"] == ["vimedcss-0"]
    assert res["false_drop_good_ref_ids"] == ["vimedcss-1"]
    assert sorted(res["false_drop_ref_ids"]) == ["vimedcss-0", "vimedcss-1"]
    assert score.FALSE_DROP_HALLUC_WER == 0.5


# ---------- 2. confidence-only filter and the share of segments with a usable no_speech_prob ----------

def test_conf_only_filter_ignores_blocklist():
    bl = [seg("Cảm ơn các bạn đã theo dõi")]
    assert score.apply_filter(bl, 5.0) == ""
    assert score.apply_filter(bl, 5.0, conf_only=True) == "Cảm ơn các bạn đã theo dõi"
    assert score.apply_filter([seg("ừ", nsp=0.8, alp=-1.5)], 5.0, conf_only=True) == ""
    assert score.apply_filter([seg("la la la", cr=3.0)], 5.0, conf_only=True) == ""


def test_nonspeech_stats_have_conf_only_hallucination_and_nsp_share():
    recs = [mk("nonspeech-0", [seg("Cảm ơn các bạn đã theo dõi")], "nonspeech"),           # only blocklist catches it
            mk("nonspeech-1", [seg("ừ", nsp=0.8, alp=-1.5), seg("a", nsp=0.0)], "nonspeech")]  # confidence rule catches seg 1
    res = score.score_run(recs, REFS, set())
    ns = res["nonspeech/clean"]
    assert ns["halluc_raw"] == 1.0
    assert ns["halluc_filt"] == pytest.approx(0.5)   # clip 1 keeps "a"
    assert ns["halluc_conf"] == 1.0                   # blocklist clip survives, clip 1 keeps "a"
    assert ns["halluc_filt"] <= ns["halluc_conf"]
    assert res["seg_total"] == 3 and res["seg_nsp_pos"] == 1


# ---------- 3. term false positives and precision ----------

def test_term_fp_stats_counts_surplus_occurrences():
    terms = [("docker",), ("kubernetes",), ("prader", "willi")]
    r = score.term_fp_stats("dùng docker và docker", "docker docker docker kubernetes", terms)
    assert r == {"tp": 2, "fp": 2}                      # docker 3 vs 2 -> 1 surplus; kubernetes 1 vs 0 -> 1
    r = score.term_fp_stats("hội chứng prader willi", "hội chứng prader willi và prader willi", terms)
    assert r == {"tp": 1, "fp": 1}
    assert score.term_fp_stats("", "", terms) == {"tp": 0, "fp": 0}


def test_speech_stats_report_term_fp_per_term_set():
    recs = [mk("vimedcss-2", [seg("xin chào các bạn docker glaucoma")]),   # two terms spoken nowhere in the reference
            mk("vimedcss-0", [seg("tôi dùng docker hai năm")])]            # one correct docker
    sets = {"list": {("docker",)}, "nat": set(), "all": {("docker",), ("glaucoma",)}}
    raw = score.score_run(recs, REFS, {"docker"}, sets)["vimedcss/clean"]["raw"]
    tf = raw["term_fp"]
    assert tf["list"] == {"tp": 1, "fp": 1, "prec": 0.5}
    assert tf["all"] == {"tp": 1, "fp": 2, "prec": pytest.approx(1 / 3)}
    assert tf["nat"] == {"tp": 0, "fp": 0, "prec": None}


# ---------- 4. vocabnat ----------

def _words(s):  # crude token counter for a hermetic test
    return len(s.split())


LIST_TERMS = [f"term{i}" for i in range(49)]  # in-prompt oracle terms in frequency order (like prompts.json)


def test_vocabnat_prompt_budget_terms_and_question():
    prompt, used = run_groq.build_vocabnat_prompt(LIST_TERMS, _words)
    assert prompt.endswith("?")
    assert 20 <= len(used) <= 30 and used == LIST_TERMS[:len(used)]   # the most frequent ones
    assert _words(prompt) <= run_groq.PROMPT_TOKEN_BUDGET
    assert all(t in prompt for t in used) and "term30" not in prompt
    assert not prompt.startswith(run_groq.ORACLE_PREFIX) and ": term0, term1" not in prompt  # sentences, not the comma list


def test_vocabnat_prompt_rejects_over_budget_and_too_few_terms():
    with pytest.raises(ValueError, match="budget"):
        run_groq.build_vocabnat_prompt(LIST_TERMS, lambda s: 10_000)
    with pytest.raises(ValueError, match="need"):
        run_groq.build_vocabnat_prompt(LIST_TERMS[:10], _words)


def test_vocabnat_template_has_one_slot_per_term():
    slots = re.findall(r"\{(\d+)\}", run_groq.NATURAL_TEMPLATE)
    assert sorted(map(int, slots)) == list(range(run_groq.NATURAL_TERM_COUNT))  # each slot used exactly once


def test_vocabnat_mode_in_items_and_azure(tmp_path):
    assert run_groq.MODES == ("plain", "vocab", "vocabnat")
    rows = [{"id": "vimedcss-a", "set": "vimedcss", "en_spans": ["x"]},
            {"id": "nonspeech-001", "set": "nonspeech", "kind": "silence_digital"}]
    import wave
    for r in rows:
        for cond in (prepare.CONDITIONS if r["set"] == "vimedcss" else ("clean",)):
            p = prepare.wav_path(r["set"], r["id"], cond, tmp_path)
            p.parent.mkdir(parents=True, exist_ok=True)
            with wave.open(str(p), "wb") as w:
                w.setnchannels(1), w.setsampwidth(2), w.setframerate(16000)
                w.writeframes(b"\0\0" * 16000)
    kinds = {i["set"]: i["prompt_kind"] for i in run_groq.build_items(rows, tmp_path, "vocabnat", None)}
    assert kinds == {"vimedcss": "oracle-nat", "nonspeech": "it-fixed"}
    prompts = {"oracle_terms_in_prompt": ["a", "b"], "vocabnat_terms": ["a"], "it_prompt": run_groq.IT_PROMPT}
    assert run_azure.phrases_for({"set": "vimedcss"}, "vocabnat", prompts) == ["a"]  # same terms as the passage
    assert run_azure.phrases_for({"set": "vimedcss"}, "vocab", prompts) == ["a", "b"]
    assert run_azure.phrases_for({"set": "nonspeech"}, "vocabnat", prompts) == list(run_azure.IT_TERMS)


def test_real_prompts_json_has_vocabnat_within_budget():
    p = STT_DIR / "runs" / "prompts.json"
    if not p.exists():
        pytest.skip("no runs/prompts.json")
    d = json.loads(p.read_text())
    assert d["vocabnat_prompt"].endswith("?")
    assert d["vocabnat_prompt_tokens"] <= d["token_budget"]
    assert 20 <= len(d["vocabnat_terms"]) <= 30
    assert set(map(str.lower, d["vocabnat_terms"])) <= set(map(str.lower, d["oracle_terms_in_prompt"]))


def test_score_all_picks_up_vocabnat_runs(runs_dir, tmp_path):  # noqa: F811
    _write(runs_dir / "groq-turbo-vocabnat.jsonl", _run("groq-turbo", "vocabnat"))
    sc = score.score_all(runs_dir, _manifest(tmp_path))
    assert "groq-turbo-vocabnat" in sc["runs"]


def _prompts_with_nat(runs_dir):
    d = json.loads((runs_dir / "prompts.json").read_text())
    d.update({"vocabnat_prompt": "p?", "vocabnat_terms": ["docker"], "vocabnat_prompt_tokens": 5,
              "vocabnat_occurrences_covered": 1})
    (runs_dir / "prompts.json").write_text(json.dumps(d))


def test_report_has_vocabnat_deltas_and_honest_labels(runs_dir, tmp_path):  # noqa: F811
    _prompts_with_nat(runs_dir)
    for cfg in ("groq-turbo", "groq-v3"):
        _write(runs_dir / f"{cfg}-vocabnat.jsonl", _run(cfg, "vocabnat", wrong_every=3))
    _, md, warns = _build(runs_dir, tmp_path)
    assert "`groq-turbo`: vocabnat trừ plain" in md and "`groq-turbo`: vocabnat trừ vocab" in md
    assert "`groq-v3`: vocabnat trừ vocab" in md
    assert "`groq-turbo` / vocabnat" in md
    assert "câu tiếng Việt tự nhiên" not in md
    assert "danh sách" in md
    assert not warns


# ---------- 5. partial runs ----------

def _first_per_group(rows):
    seen, out = set(), []
    for r in rows:
        k = (r["set"], r["cond"])
        if k not in seen:
            seen.add(k)
            out.append(r)
    return out


def test_partial_run_is_flagged_and_never_best(runs_dir, tmp_path):  # noqa: F811
    for f in runs_dir.glob("groq-v3-*"):
        f.unlink()                                            # leave turbo (wrong) so a perfect partial would win
    _write(runs_dir / "fw-whisper-v3-plain.jsonl", _first_per_group(_run("fw-whisper-v3", "plain")))  # --limit 1
    sc, md, warns = _build(runs_dir, tmp_path)
    assert any("fw-whisper-v3-plain" in w and "CHƯA ĐỦ" in w for w in warns)
    assert "CẢNH BÁO" in md
    summary = md.split("## Tóm tắt")[1].split("### Ghi chú")[0]
    best = next(l for l in summary.splitlines() if "WER thấp nhất" in l)
    assert "fw-whisper-v3" not in best and "groq-turbo" in best
    assert "`fw-whisper-v3`" not in summary          # excluded from the headline summary too
    assert "fw-whisper-v3" in md.split("## Kết quả ViMedCSS: WER và CER")[1]  # but still visible in the tables


def test_error_records_make_a_run_partial(runs_dir, tmp_path):  # noqa: F811
    rows = _run("groq-v3", "plain")
    rows[0] = {"id": rows[0]["id"], "set": "vimedcss", "cond": "clean", "config": "groq-v3", "mode": "plain", "error": "boom"}
    _write(runs_dir / "groq-v3-plain.jsonl", rows)
    _, md, warns = _build(runs_dir, tmp_path)
    assert any("groq-v3-plain" in w and "CHƯA ĐỦ" in w for w in warns)


def test_complete_runs_are_not_flagged(runs_dir, tmp_path):  # noqa: F811
    _, md, warns = _build(runs_dir, tmp_path)
    assert not warns and " (CHƯA ĐỦ)" not in md and "CẢNH BÁO" not in md


# ---------- 6. paired deltas align by id ----------

def _shuffled(rows, seed=1):
    import random
    rows = list(rows)
    random.Random(seed).shuffle(rows)
    return rows


def test_shuffled_ids_still_pair(runs_dir, tmp_path):  # noqa: F811
    _, base_md, _ = _build(runs_dir, tmp_path)
    _write(runs_dir / "groq-v3-vocab.jsonl", _shuffled(_run("groq-v3", "vocab")))
    sc = score.score_all(runs_dir, _manifest(tmp_path))
    md, warns = report.build(sc, "2026-11-03")
    assert not warns
    delta = lambda m: [l for l in m.splitlines() if l.startswith("| `groq-v3`: vocab trừ plain")]  # noqa: E731
    assert delta(md) == delta(base_md) and len(delta(md)) == 3


def test_partial_overlap_warns_and_pairs_on_the_intersection(runs_dir, tmp_path):  # noqa: F811
    sc = score.score_all(runs_dir, _manifest(tmp_path))
    sc["runs"]["groq-v3-vocab"]["vimedcss/clean"]["raw"]["ids"][0] = "zz"   # same n, one id differs
    md, warns = report.build(sc, "2026-11-03")
    assert any("giao" in w and "`groq-v3`: vocab trừ plain" in w and "3 id chung" in w for w in warns)
    assert "| `groq-v3`: vocab trừ plain | clean |" in md  # still produced on the shared ids


def test_summary_label_follows_the_tuple_when_a_condition_is_missing(runs_dir, tmp_path):  # noqa: F811
    # noisy ids of turbo-plain no longer match anything: the noisy delta is dropped, clean and badmic must keep their labels
    sc = score.score_all(runs_dir, _manifest(tmp_path))
    sc["runs"]["groq-turbo-plain"]["vimedcss/noisy"]["raw"]["ids"] = ["zz"] * 4
    md, warns = report.build(sc, "2026-11-03")
    line = next(l for l in md.splitlines() if "**Model (plain, Groq)**" in l)
    assert "noisy: turbo" not in line
    assert "clean: turbo 44,4%, v3 0,0%" in line and "badmic: turbo 44,4%, v3 0,0%" in line
    assert warns


# ---------- minor items ----------

def test_records_carry_the_run_date():
    rec = run_groq.make_record({"id": "x", "set": "vimedcss", "cond": "clean", "duration_s": 1.0, "prompt_kind": None},
                               "groq-turbo", "plain", {"text": "a", "segments": []}, 0.5, 0)
    assert rec["run_date"] == date.today().isoformat()
    rec = run_groq.make_record({"id": "x", "set": "vimedcss", "cond": "clean", "duration_s": 1.0, "prompt_kind": None},
                               "groq-turbo", "plain", {"text": "a", "segments": []}, 0.5, 0, run_date="2026-10-15")
    assert rec["run_date"] == "2026-10-15"


def test_report_prints_run_date_per_host_not_the_report_date(runs_dir, tmp_path):  # noqa: F811
    for f in runs_dir.glob("groq-*.jsonl"):
        f.write_text("".join(json.dumps(dict(json.loads(l), run_date="2026-10-15")) + "\n"
                             for l in f.read_text().splitlines() if l.strip()))
    _, md, _ = _build(runs_dir, tmp_path)
    assert "ngày chạy Groq: 2026-10-15" in md
    assert "phục vụ ngày 2026-11-03" not in md          # report date is not a run date
    assert f"ngày {run_groq.GROQ_PRICE_CHECKED}" in md  # price date is its own constant


def test_run_date_falls_back_to_file_date_and_says_so(runs_dir, tmp_path):  # noqa: F811
    _, md, _ = _build(runs_dir, tmp_path)
    assert "chưa ghi trong file" in md


def test_notebook_pins_model_revision_and_runs_three_modes():
    import json as j
    nb = j.loads((STT_DIR / "kaggle_faster_whisper.ipynb").read_text())
    src = "\n".join("".join(c["source"]) for c in nb["cells"] if c["cell_type"] == "code")
    assert 'revision=REVISIONS[cfg]["revision"]' in src
    assert 'MODES = ("plain", "vocab", "vocabnat")' in src
    assert "run_date" in src


def test_docs_are_honest_about_gigaspeech_badmic_and_flags():
    readme = (STT_DIR / "README.md").read_text()
    assert "--notes" not in readme
    assert "chưa hỗ trợ" in readme.lower() or "not supported" in readme.lower()
    assert "codec" in readme.lower() and "vocabnat" in readme
    kaggle = (STT_DIR / "KAGGLE.md").read_text()
    assert "vocabnat" in kaggle and "ngày chạy" in kaggle


def test_report_states_gigaspeech_unsupported_and_badmic_is_a_codec_simulation(runs_dir, tmp_path):  # noqa: F811
    _, md, _ = _build(runs_dir, tmp_path)
    assert "chưa hỗ trợ" in md and "phi thương mại" in md
    assert "mô phỏng codec" in md and "WebRTC" in md


def test_unanchored_spans_are_counted(tmp_path):
    refs = {"vimedcss-0": {"id": "vimedcss-0", "set": "vimedcss", "text": "tôi dùng docker", "en_spans": ["docker", "Kube Ctl"]}}
    st = score.cs_stats(refs["vimedcss-0"]["text"], "tôi dùng docker kube ctl", refs["vimedcss-0"]["en_spans"])
    assert st["terms_unanchored"] == 1 and st["terms_unanchored_hit"] == 1
    assert score.count_unanchored([refs["vimedcss-0"]]) == {"en_spans": 2, "unanchored": 1}


def test_report_quantifies_unanchored_spans_in_oracle_caveat(runs_dir, tmp_path):  # noqa: F811
    sc, md, _ = _build(runs_dir, tmp_path)
    f = sc["facts"]
    assert f["en_spans_total"] == 3 and f["en_spans_unanchored"] == 0
    assert "không tìm thấy trong bản chuẩn" in md


# ---------- report columns ----------

def test_report_has_new_columns_and_split_false_drop(runs_dir, tmp_path):  # noqa: F811
    _, md, _ = _build(runs_dir, tmp_path)
    assert "sau lọc (chỉ luật độ tin cậy)" in md
    assert "ảo giác trên câu có lời bị lọc bắt" in md and "cắt nhầm thật" in md
    assert "FP thuật ngữ" in md and "Precision thuật ngữ" in md
    assert "no_speech_prob > 0" in md                 # share of segments with a usable signal
    assert "log production" in md                     # blocklist provenance
    assert "clip tham chiếu khác nhau" in md


def test_notes_keep_no_digits_and_mention_concentration():
    assert not any(ch.isdigit() for n in report.HAND_NOTES for ch in n)
    assert any("tập trung" in n for n in report.HAND_NOTES)


def test_vocabnat_summary_counts_utterances_replaced_almost_entirely(runs_dir, tmp_path):  # noqa: F811
    _prompts_with_nat(runs_dir)
    for cfg in ("groq-turbo", "groq-v3"):
        _write(runs_dir / f"{cfg}-vocabnat.jsonl", _run(cfg, "vocabnat", wrong_every=2))   # 2 of 4 utterances fully wrong
    _, md, _ = _build(runs_dir, tmp_path)
    line = next(l for l in md.splitlines() if l.startswith("3. **Vocabnat"))
    assert "bị thay gần như cả câu" in line and "plain/vocab/vocabnat 6/6/6" in line and "plain/vocab/vocabnat 0/0/6" in line


# ---------- residual fixes: wiped-but-half-right, vocabnat build failure, prompt copying ----------

def test_false_drop_counts_wiped_utterances_that_were_half_right():
    recs = [
        mk("vimedcss-1", [seg("bệnh nhân bị glaucoma a b c d", cr=3.0)]),   # wiped, 4/5 ref words right but WER > 0.5
        mk("vimedcss-0", [seg("Cảm ơn các bạn đã theo dõi")]),              # wiped, nothing right
        mk("vimedcss-2", [seg("xin chào các bạn")]),                         # kept
    ]
    res = score.score_run(recs, REFS, set())["vimedcss/clean"]
    assert res["false_drop_halluc"] == 2 and res["false_drop_good"] == 0     # the WER split calls both hallucination
    assert res["false_drop_half_right"] == 1 and res["false_drop_half_right_halluc"] == 1
    assert res["false_drop_half_right_ref_ids"] == ["vimedcss-1"]
    assert score.FALSE_DROP_HALF_RIGHT == 0.5


def test_report_states_half_right_count_and_criterion(runs_dir, tmp_path):  # noqa: F811
    _, md, _ = _build(runs_dir, tmp_path)
    line = next(l for l in md.splitlines() if "**Câu có lời bị bộ lọc xoá" in l)
    assert "nửa số từ" in line and "model đã bịa cả câu" not in line
    assert "WER câu chưa lọc trên 50%" in line


def _rows_small():
    return [{"id": f"vimedcss-{i}", "set": "vimedcss", "en_spans": [f"t{i}", f"u{i}"]} for i in range(3)]


def test_build_prompts_survives_missing_vocabnat_terms():
    # 3 rows -> 6 terms, fewer than NATURAL_TERM_COUNT: vocabnat cannot be built, plain and vocab still can
    p = run_groq.build_prompts(_rows_small(), count_tokens=_words)
    assert p["oracle_prompt"] and p["oracle_terms_in_prompt"] and p["it_prompt"]
    assert "need" in p["vocabnat_unavailable"]
    assert "vocabnat_prompt" not in p and "vocabnat_terms" not in p


def test_build_prompts_keeps_vocabnat_when_it_builds():
    rows = [{"id": f"vimedcss-{i}", "set": "vimedcss", "en_spans": [f"t{i}"]} for i in range(30)]
    p = run_groq.build_prompts(rows, count_tokens=_words)
    assert "vocabnat_unavailable" not in p and p["vocabnat_prompt"].endswith("?")


def test_only_vocabnat_mode_fails_when_vocabnat_is_unavailable():
    p = run_groq.build_prompts(_rows_small(), count_tokens=_words)
    run_groq.require_vocabnat(p, "plain")
    run_groq.require_vocabnat(p, "vocab")
    with pytest.raises(SystemExit, match="vocabnat"):
        run_groq.require_vocabnat(p, "vocabnat")


def test_pack_kaggle_still_works_when_vocabnat_is_unavailable(tmp_path):
    import zipfile
    import pack_kaggle
    (tmp_path / "data" / "vimedcss" / "clean").mkdir(parents=True)
    (tmp_path / "data" / "vimedcss" / "clean" / "a.wav").write_bytes(b"RIFF")
    (tmp_path / "manifest.jsonl").write_text("".join(json.dumps(r) + "\n" for r in _rows_small()))
    out = tmp_path / "b.zip"
    pack_kaggle.build_bundle(tmp_path, out, prompts_fn=lambda rows: run_groq.build_prompts(rows, count_tokens=_words))
    with zipfile.ZipFile(out) as z:
        d = json.loads(z.read("prompts.json"))
    assert d["oracle_prompt"] and "vocabnat_unavailable" in d


PASSAGE = "hôm nay thầy nhắc đến virus gen và colagen sau đó thầy so sánh"


def test_prompt_copy_counts_ngrams_in_hypothesis_but_not_in_reference():
    ref = "tôi dùng docker hai năm"
    assert score.prompt_copy(ref, "hôm nay thầy nhắc đến virus", PASSAGE)          # 4-gram of the passage, not in ref
    assert not score.prompt_copy(ref, "tôi dùng docker hai năm", PASSAGE)           # no overlap
    assert not score.prompt_copy(ref, "hôm nay thầy", PASSAGE)                      # only 3 words shared
    assert not score.prompt_copy("hôm nay thầy nhắc đến virus", "hôm nay thầy nhắc đến virus", PASSAGE)  # the speaker said it
    assert score.PROMPT_COPY_NGRAM == 4


def test_score_run_reports_prompt_copy_only_for_vocabnat():
    recs = [mk("vimedcss-0", [seg("hôm nay thầy nhắc đến virus gen")]), mk("vimedcss-2", [seg("xin chào các bạn")])]
    assert score.score_run(recs, REFS, set(), copy_prompt=PASSAGE)["vimedcss/clean"]["prompt_copy"] == 1
    assert score.score_run(recs, REFS, set())["vimedcss/clean"]["prompt_copy"] is None


def test_score_all_passes_the_passage_to_vocabnat_runs_only(runs_dir, tmp_path):  # noqa: F811
    d = json.loads((runs_dir / "prompts.json").read_text())
    d.update({"vocabnat_prompt": "tôi dùng docker hai năm rồi", "vocabnat_terms": ["docker"], "vocabnat_prompt_tokens": 5,
              "vocabnat_occurrences_covered": 1})
    (runs_dir / "prompts.json").write_text(json.dumps(d))
    _write(runs_dir / "groq-turbo-vocabnat.jsonl", _run("groq-turbo", "vocabnat"))
    sc = score.score_all(runs_dir, _manifest(tmp_path))
    assert "vocabnat_prompt" not in sc["prompts"]                                  # prompt text stays out of scores.json
    # hypotheses equal the references, which contain the 4-gram "tôi dùng docker hai": not copying
    assert sc["runs"]["groq-turbo-vocabnat"]["vimedcss/clean"]["prompt_copy"] == 0
    assert sc["runs"]["groq-turbo-vocab"]["vimedcss/clean"]["prompt_copy"] is None


def test_report_shows_prompt_copy_per_vocabnat_run(runs_dir, tmp_path):  # noqa: F811
    d = json.loads((runs_dir / "prompts.json").read_text())
    d.update({"vocabnat_prompt": "hôm nay thầy nhắc đến sai hết", "vocabnat_terms": ["docker"], "vocabnat_prompt_tokens": 5,
              "vocabnat_occurrences_covered": 1})
    (runs_dir / "prompts.json").write_text(json.dumps(d))
    for cfg in ("groq-turbo", "groq-v3"):
        rows = _run(cfg, "vocabnat")
        for r in rows:  # one utterance per condition copies the passage
            if r["ref_id"] == "vimedcss-0":
                r["text"] = "hôm nay thầy nhắc đến"
                r["segments"][0]["text"] = r["text"]
        _write(runs_dir / f"{cfg}-vocabnat.jsonl", rows)
    _, md, _ = _build(runs_dir, tmp_path)
    line = next(l for l in md.splitlines() if "**Vocabnat (" in l)
    assert "sao chép" in line and "4 âm tiết" in line
    assert line.count("vocabnat 3 (clean 1, noisy 1, badmic 1)") == 2          # one per config, three conditions


def test_hand_notes_mention_prompt_copying():
    assert any("chép" in n and "prompt" in n for n in report.HAND_NOTES)
    assert not any(ch.isdigit() for n in report.HAND_NOTES for ch in n)


def test_report_text_residual_fixes(runs_dir, tmp_path):  # noqa: F811
    _prompts_with_nat(runs_dir)
    rows = _run("groq-turbo", "vocabnat")
    rows[-1] = _rec("groq-turbo", "vocabnat", "nonspeech", "nonspeech-1", "clean", "ừ ừ")   # survives the filter: an example
    _write(runs_dir / "groq-turbo-vocabnat.jsonl", rows)
    _, md, _ = _build(runs_dir, tmp_path)
    assert "một số lượt chưa ghi trong file" in md
    assert "hoặc có bản ghi lỗi" not in md and "chỉ so n" in md
    assert "trên 80% (Claude chọn)" in md                                             # the 0.8 threshold
    cach_do = md.split("## Cách đo")[1].split("## Kết quả ViMedCSS: WER")[0]
    assert "80%" in cach_do and "50%" in cach_do and "chưa tinh chỉnh" in cach_do
    assert "Ví dụ còn lại sau lọc ở các lượt vocab và vocabnat: " in md


def test_turbo_sentence_is_narrowed_to_the_dead_rule(runs_dir, tmp_path):  # noqa: F811
    rows = _run("groq-turbo", "plain")
    for r in rows:
        for s in r["segments"]:
            s["no_speech_prob"] = 0.0
    _write(runs_dir / "groq-turbo-plain.jsonl", rows)
    _, md, _ = _build(runs_dir, tmp_path)
    line = next(l for l in md.splitlines() if "**Bịa trên clip không lời**" in l)
    assert "luật độ tin cậy không thể bắt gì" not in line
    assert "luật no_speech" in line and "compression" in line.split("không có segment nào có no_speech_prob > 0")[1]
