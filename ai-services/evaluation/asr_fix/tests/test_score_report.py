"""apply_fix -> score_fix -> report trên dữ liệu nhỏ tự dựng (không STT/LLM thật)."""
import json
from pathlib import Path

import pytest

import apply_fix
import report
import score_fix

KIT = Path(__file__).resolve().parents[1] / "kit"


def _write_kit_audio(tmp_path: Path) -> Path:
    data = tmp_path / "data"
    sdir = data / "nguoi1"
    sdir.mkdir(parents=True)
    ids = ["s05", "s07"]
    (sdir / "meta.jsonl").write_text("\n".join(json.dumps({"id": i, "file": f"nguoi1_{i}.wav"}) for i in ids) + "\n",
                                     encoding="utf-8")
    for i in ids:
        (sdir / f"nguoi1_{i}.wav").write_bytes(b"RIFF")
    return data


def test_score_and_report_end_to_end(tmp_path):  # 2 bản ghi -> scores có term_acc, wer, p95; report có "Lưu ý"
    data = _write_kit_audio(tmp_path)
    source = tmp_path / "raw.jsonl"
    source.write_text(
        json.dumps({"id": "nguoi1_s05", "text": " Em cache kết quả truy vấn nặng trong Redis, hết hạn sau mười phút.",
                    "model": "whisper-large-v3", "run_date": "2026-11-03"}) + "\n"
        + json.dumps({"id": "nguoi1_s07", "text": "Em dùng ORM mà viết SQL thuần, vì em muốn kiểm soát từng câu truy vấn.",
                      "model": "whisper-large-v3", "run_date": "2026-11-03"}) + "\n", encoding="utf-8")
    runs = tmp_path / "runs"
    out = runs / "r1" / "kit-none.jsonl"
    assert apply_fix.main(["--round", "r1", "--set", "kit", "--source", str(source), "--layers", "none", "--out", str(out),
                           "--kit-dir", str(KIT), "--data-dir", str(data)]) == 0
    recs = [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines()]
    assert [r["id"] for r in recs] == ["nguoi1_s05", "nguoi1_s07"]
    assert all(r["fixed"] == r["raw"] and r["added_ms"] == 0 and r["replacements"] == [] and r["llm"] == "none"
               for r in recs)
    scores_path = runs / "scores-r1.json"
    assert score_fix.main(["--round", "r1", "--run", str(out), "--kit-dir", str(KIT), "--runs-dir", str(runs)]) == 0
    scores = json.loads(scores_path.read_text(encoding="utf-8"))
    run = scores["runs"]["kit-none"]
    assert run["n"] == 2 and run["term_acc"] == 1.0 and run["wer"] == pytest.approx(run["wer_raw"])
    assert run["violations"]["negation"] == 0 and run["added_ms"]["p95"] == 0
    assert run["llm"] == {"none": 2} and set(run["by_speaker"]) == {"nguoi1"}
    assert set(run["by_kind"]) == {"multi_term", "negation"}
    # câu s07 thô bỏ "không": WER thô > 0 nhưng thuật ngữ vẫn đủ
    assert run["wer"] > 0
    md = report.main(["--round", "r1", "--runs-dir", str(runs), "--out-dir", str(tmp_path), "--date", "2026-11-11",
                      "--ledger", str(runs / "cost-ledger.jsonl")])
    text = (tmp_path / "ket-qua-2026-11-11-r1.md").read_text(encoding="utf-8")
    assert md == 0 and "Lưu ý" in text and "1 người nói" in text and "whisper-large-v3" in text
    assert "kit-none" in text and "p95" in text and "Chi phí" in text


def test_apply_fix_kit_text_needs_no_source(tmp_path):
    out = tmp_path / "t.jsonl"
    assert apply_fix.main(["--round", "r", "--set", "kit-text", "--layers", "none", "--out", str(out),
                           "--kit-dir", str(KIT)]) == 0
    recs = [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines()]
    assert len(recs) == 50 and recs[0]["id"] == "s01" and recs[0]["raw"] == recs[0]["fixed"]
    assert recs[0]["raw"].startswith("Em dùng FastAPI")


def test_apply_fix_rejects_unknown_layers(tmp_path):
    with pytest.raises(SystemExit):
        apply_fix.main(["--round", "r", "--set", "kit-text", "--layers", "9", "--out", str(tmp_path / "x.jsonl"),
                        "--kit-dir", str(KIT)])


def test_apply_fix_thresholds_need_layer_2(tmp_path):
    with pytest.raises(SystemExit):
        apply_fix.main(["--round", "r", "--set", "kit-text", "--layers", "none", "--replace-min", "0.9",
                        "--out", str(tmp_path / "x.jsonl"), "--kit-dir", str(KIT)])


def test_apply_fix_layer2_kit_text_changes_nothing(tmp_path):  # chữ kit đúng không bị lớp 2 đụng tới
    out = tmp_path / "k2.jsonl"
    assert apply_fix.main(["--round", "r", "--set", "kit-text", "--layers", "2", "--replace-min", "0.9",
                           "--out", str(out), "--kit-dir", str(KIT)]) == 0
    recs = [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines()]
    assert len(recs) == 50 and all(r["fixed"] == r["raw"] and r["replacements"] == [] for r in recs)
    assert all(r["added_ms"] > 0 for r in recs)
    meta = json.loads(out.with_suffix(".meta.json").read_text(encoding="utf-8"))
    assert meta["layers"] == "2" and meta["replace_min"] == 0.9 and meta["split"] == "all"


def _techtest_fixture(tmp_path: Path, labels: list[dict]) -> tuple[Path, Path, Path]:
    man = tmp_path / "m.jsonl"
    man.write_text("\n".join(json.dumps({"id": f"techtest-{i}", "set": "techtest", "text": f"em dùng kafka {i}",
                                         "duration_s": 2.0}) for i in (1, 2, 3, 4)) + "\n", encoding="utf-8")
    lab = tmp_path / "t.jsonl"
    lab.write_text("".join(json.dumps(r) + "\n" for r in labels), encoding="utf-8")
    src = tmp_path / "src.jsonl"
    src.write_text(  # techtest-1: segments + hậu tố `__clean`; techtest-2: text; techtest-3: lỗi; techtest-4: vắng
        json.dumps({"id": "techtest-1__clean", "segments": [{"text": " em dùng"}, {"text": "kafka 1"}], "model": "m"}) + "\n"
        + json.dumps({"id": "techtest-2", "text": " em dùng ka ka 2"}) + "\n"
        + json.dumps({"id": "techtest-3", "error": "429"}) + "\n", encoding="utf-8")
    return man, lab, src


def _run_techtest(tmp_path: Path, labels: list[dict]):
    man, lab, src = _techtest_fixture(tmp_path, labels)
    out = tmp_path / "runs" / "techtest-none.jsonl"
    assert apply_fix.main(["--round", "r", "--set", "techtest", "--source", str(src), "--layers", "none", "--out", str(out),
                           "--stt-manifest", str(man), "--labels", str(lab)]) == 0
    meta = json.loads(out.with_suffix(".meta.json").read_text(encoding="utf-8"))
    return out, meta, man, lab


def test_apply_fix_techtest_uses_labelled_rows_only_when_labels_exist(tmp_path):
    out, meta, man, lab = _run_techtest(tmp_path, [{"id": "techtest-1", "terms": ["Kafka"], "checked": True},
                                                  {"id": "techtest-2", "terms": ["Kafka"], "checked": True},
                                                  {"id": "techtest-4", "terms": ["Kafka"], "checked": False}])
    recs = [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines()]
    assert [r["id"] for r in recs] == ["techtest-1", "techtest-2"]
    assert recs[0]["raw"] == "em dùng kafka 1" and recs[1]["raw"] == "em dùng ka ka 2"
    assert meta["rows_used"] == "chỉ câu có nhãn" and meta["missing_in_source"] == 0 and meta["stt_models"] == ["m"]
    runs = tmp_path / "scores"
    assert score_fix.main(["--round", "r", "--run", str(out), "--runs-dir", str(runs), "--stt-manifest", str(man),
                           "--labels", str(lab)]) == 0
    run = json.loads((runs / "scores-r.json").read_text(encoding="utf-8"))["runs"]["techtest-none"]
    assert run["n"] == 2 and run["n_labelled"] == 2 and run["term_acc"] == 0.5  # "ka ka" không ghép thành kafka


def test_apply_fix_techtest_uses_all_rows_without_reviewed_labels(tmp_path):
    out, meta, *_ = _run_techtest(tmp_path, [{"id": "techtest-1", "terms": ["Kafka"], "checked": False}])
    recs = [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines()]
    assert [r["id"] for r in recs] == ["techtest-1", "techtest-2"]  # dòng lỗi và dòng vắng không có chữ thô
    assert meta["rows_used"].startswith("tất cả câu") and meta["missing_in_source"] == 2
    md_dir = tmp_path / "md"
    runs = tmp_path / "scores"
    score_fix.main(["--round", "r", "--run", str(out), "--runs-dir", str(runs), "--stt-manifest", str(tmp_path / "m.jsonl"),
                    "--labels", str(tmp_path / "t.jsonl")])
    report.main(["--round", "r", "--runs-dir", str(runs), "--out-dir", str(md_dir), "--date", "2026-11-11",
                 "--ledger", str(tmp_path / "l.jsonl")])
    text = (md_dir / "ket-qua-2026-11-11-r.md").read_text(encoding="utf-8")
    assert "2 câu thiếu chữ thô trong nguồn" in text and "tất cả câu (chưa có nhãn đã soát)" in text


def _techtest_report(tmp_path: Path, notes: list[str] | None = None, round_name: str = "r") -> tuple[str, Path]:
    """Chạy apply_fix -> score_fix -> report trên tech-test giả (nguồn có prompt_kind/mode, một chữ thô có chữ số)."""
    man, lab, _ = _techtest_fixture(tmp_path, [{"id": "techtest-1", "terms": ["Kafka"], "checked": True},
                                              {"id": "techtest-2", "terms": ["Kafka"], "checked": True}])
    src = tmp_path / "plain.jsonl"
    src.write_text(
        json.dumps({"id": "techtest-1", "text": " em dùng kafka 1", "model": "whisper-large-v3", "mode": "plain",
                    "prompt_kind": None, "run_date": "2026-11-03"}) + "\n"
        + json.dumps({"id": "techtest-2", "text": " em dùng kafka hai", "model": "whisper-large-v3", "mode": "plain",
                      "prompt_kind": None, "run_date": "2026-11-03"}) + "\n", encoding="utf-8")
    runs = tmp_path / "runs"
    out = runs / round_name / "techtest-none.jsonl"
    apply_fix.main(["--round", round_name, "--set", "techtest", "--source", str(src), "--layers", "none", "--out", str(out),
                    "--stt-manifest", str(man), "--labels", str(lab)])
    score_fix.main(["--round", round_name, "--run", str(out), "--runs-dir", str(runs), "--stt-manifest", str(man),
                    "--labels", str(lab)])
    args = ["--round", round_name, "--runs-dir", str(runs), "--out-dir", str(tmp_path / "md"), "--date", "2026-11-11",
            "--ledger", str(runs / "l.jsonl")]
    for n in notes or []:
        args += ["--note", n]
    assert report.main(args) == 0
    return (tmp_path / "md" / f"ket-qua-2026-11-11-{round_name}.md").read_text(encoding="utf-8"), runs


def test_report_prints_generated_round_notes(tmp_path):
    text, _ = _techtest_report(tmp_path)
    assert "STT thật (`techtest-none`): whisper-large-v3, không prompt, mode plain; chữ thô từ `plain.jsonl`" in text  # (a)
    assert "1/2 chữ thô có chữ số" in text  # (b) tính từ dữ liệu: chỉ techtest-1 có chữ số
    assert "chỉ 2 câu có chữ Anh" in text  # (c)
    assert "khác cách đếm với 60,7 %" in text  # (d)


def test_report_prompt_kind_is_read_from_source(tmp_path):
    src = tmp_path / "s.jsonl"
    src.write_text(json.dumps({"id": "techtest-1", "text": "x", "model": "m", "mode": "vocab", "prompt_kind": "jd"}) + "\n",
                   encoding="utf-8")
    _, info = apply_fix.source_texts(src)
    assert info["stt_prompt_kinds"] == ["jd"] and info["stt_modes"] == ["vocab"]


def test_report_notes_persist_in_notes_json(tmp_path):
    text, runs = _techtest_report(tmp_path, ["nhãn do Claude gắn", "ghi chú hai"])
    assert "- nhãn do Claude gắn" in text and "- ghi chú hai" in text
    assert json.loads((runs / "r" / "notes.json").read_text(encoding="utf-8")) == ["nhãn do Claude gắn", "ghi chú hai"]
    # chạy lại không có --note: ghi chú còn; có --note trùng: không nhân đôi
    again = report.main(["--round", "r", "--runs-dir", str(runs), "--out-dir", str(tmp_path / "md"), "--date", "2026-11-11",
                         "--ledger", str(runs / "l.jsonl"), "--note", "ghi chú hai"])
    text2 = (tmp_path / "md" / "ket-qua-2026-11-11-r.md").read_text(encoding="utf-8")
    assert again == 0 and "- nhãn do Claude gắn" in text2 and text2.count("- ghi chú hai") == 1


def _layer2_techtest(tmp_path: Path, split: str):
    man, lab, _ = _techtest_fixture(tmp_path, [{"id": f"techtest-{i}", "terms": ["FastAPI"], "checked": True}
                                              for i in (1, 2, 3, 4)])
    src = tmp_path / "raw.jsonl"
    src.write_text("".join(json.dumps({"id": f"techtest-{i}", "text": " em dùng phát a pi", "model": "m"}) + "\n"
                           for i in (1, 2, 3, 4)), encoding="utf-8")
    out = tmp_path / f"t-{split}.jsonl"
    assert apply_fix.main(["--round", "r", "--set", "techtest", "--source", str(src), "--layers", "2", "--split", split,
                           "--out", str(out), "--stt-manifest", str(man), "--labels", str(lab)]) == 0
    recs = [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines()]
    return recs, json.loads(out.with_suffix(".meta.json").read_text(encoding="utf-8"))


def test_apply_fix_layer2_techtest_replaces_and_splits(tmp_path):  # split_of: 2 -> test; 1, 3, 4 -> tune
    recs, meta = _layer2_techtest(tmp_path, "test")
    assert [r["id"] for r in recs] == ["techtest-2"] and meta["split"] == "test" and "test" in meta["rows_used"]
    assert recs[0]["fixed"] == "em dùng FastAPI" and recs[0]["raw"] == "em dùng phát a pi"
    assert recs[0]["replacements"][0]["replacement"] == "FastAPI" and recs[0]["added_ms"] > 0
    recs, _ = _layer2_techtest(tmp_path, "tune")
    assert [r["id"] for r in recs] == ["techtest-1", "techtest-3", "techtest-4"]


def test_apply_fix_split_only_for_techtest(tmp_path):
    with pytest.raises(SystemExit):
        apply_fix.main(["--round", "r", "--set", "kit-text", "--layers", "none", "--split", "test",
                        "--out", str(tmp_path / "x.jsonl"), "--kit-dir", str(KIT)])


def test_aggregate_in_vocab_term_accuracy_counts_only_terms_of_the_row_vocabulary():
    row = {"text": "em dùng FastAPI và Docker", "terms": ["FastAPI", "Docker"]}
    rec = {"raw": "em dùng phát a pi và Docker", "fixed": "em dùng FastAPI và Docker", "added_ms": 1.0, "llm": "none",
           "vocab": ["FastAPI", "Kafka"]}
    agg = score_fix.aggregate([(rec, row)])
    assert agg["term_acc_raw"] == 0.5 and agg["term_acc"] == 1.0  # cả hai thuật ngữ
    assert agg["terms_vocab"] == 1 and agg["term_acc_vocab_raw"] == 0.0 and agg["term_acc_vocab"] == 1.0  # chỉ FastAPI


def test_aggregate_in_vocab_is_none_without_vocab_field():  # run cũ (vòng goc) không ghi từ vựng
    row = {"text": "em dùng FastAPI", "terms": ["FastAPI"]}
    rec = {"raw": "em dùng FastAPI", "fixed": "em dùng FastAPI", "added_ms": 0.0, "llm": "none"}
    agg = score_fix.aggregate([(rec, row)])
    assert agg["terms_vocab"] == 0 and agg["term_acc_vocab"] is None and agg["term_acc_vocab_raw"] is None


def _fastapi_techtest(tmp_path: Path) -> tuple[Path, Path, Path]:
    man = tmp_path / "m.jsonl"
    man.write_text("".join(json.dumps({"id": f"techtest-{i}", "set": "techtest", "text": "em dùng FastAPI",
                                       "duration_s": 2.0}) + "\n" for i in (1, 2, 3, 4)), encoding="utf-8")
    lab = tmp_path / "t.jsonl"
    lab.write_text("".join(json.dumps({"id": f"techtest-{i}", "terms": ["FastAPI"], "checked": True}) + "\n"
                           for i in (1, 2, 3, 4)), encoding="utf-8")
    src = tmp_path / "raw.jsonl"
    src.write_text("".join(json.dumps({"id": f"techtest-{i}", "text": " em dùng phát a pi", "model": "m"}) + "\n"
                           for i in (1, 2, 3, 4)), encoding="utf-8")
    return man, lab, src


def test_in_vocab_accuracy_end_to_end_and_report_columns(tmp_path):
    man, lab, src = _fastapi_techtest(tmp_path)
    out = tmp_path / "runs" / "r" / "techtest-2-test.jsonl"
    assert apply_fix.main(["--round", "r", "--set", "techtest", "--source", str(src), "--layers", "2", "--split", "test",
                           "--out", str(out), "--stt-manifest", str(man), "--labels", str(lab)]) == 0
    recs = [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines()]
    assert recs[0]["vocab"] == ["FastAPI"]
    runs = tmp_path / "runs"
    assert score_fix.main(["--round", "r", "--run", str(out), "--runs-dir", str(runs), "--stt-manifest", str(man),
                           "--labels", str(lab)]) == 0
    run = json.loads((runs / "scores-r.json").read_text(encoding="utf-8"))["runs"]["techtest-2-test"]
    assert run["terms_vocab"] == 1 and run["term_acc_vocab_raw"] == 0.0 and run["term_acc_vocab"] == 1.0
    report.main(["--round", "r", "--runs-dir", str(runs), "--out-dir", str(tmp_path / "md"), "--date", "2026-11-11",
                 "--ledger", str(tmp_path / "l.jsonl")])
    text = (tmp_path / "md" / "ket-qua-2026-11-11-r.md").read_text(encoding="utf-8")
    assert "term_acc trong từ vựng thô" in text and "term_acc trong từ vựng sau sửa" in text
    assert "| 0.0% | 100.0% | 0.0% | 100.0% |" in text  # term_acc thô/sau sửa, rồi trong-từ-vựng thô/sau sửa


def test_apply_fix_none_layer_also_records_the_vocabulary(tmp_path):
    man, lab, src = _fastapi_techtest(tmp_path)
    out = tmp_path / "n.jsonl"
    assert apply_fix.main(["--round", "r", "--set", "techtest", "--source", str(src), "--layers", "none",
                           "--out", str(out), "--stt-manifest", str(man), "--labels", str(lab)]) == 0
    assert json.loads(out.read_text(encoding="utf-8").splitlines()[0])["vocab"] == ["FastAPI"]


def test_sweep_writes_table_from_code_and_report_renders_it(tmp_path):
    import sweep

    man, lab, src = _fastapi_techtest(tmp_path)
    runs = tmp_path / "runs"
    res = sweep.run_sweep("r", src, [0.75, 0.85, 0.95], runs_dir=runs, kit_dir=KIT, stt_manifest=man, labels=lab)
    assert [row["replace_min"] for row in res["rows"]] == [0.75, 0.85, 0.95]
    by = {row["replace_min"]: row for row in res["rows"]}
    assert by[0.75]["replacements"] == 3 and by[0.95]["replacements"] == 0  # tune: techtest-1, 3, 4
    assert by[0.85]["kit_changed"] == 0 and by[0.85]["ok"]  # mức mặc định không đụng câu kit đúng
    chosen = min(row["replace_min"] for row in res["rows"] if row["ok"])  # mức nhỏ nhất đạt tiêu chí
    assert res["chosen"] == chosen <= 0.85 and by[0.95]["ok"]
    assert by[0.75]["term_acc_vocab"] == 1.0 and by[0.75]["term_acc_vocab_raw"] == 0.0
    assert json.loads((runs / "r" / "sweep.json").read_text(encoding="utf-8"))["chosen"] == chosen
    # report cần scores của vòng; dựng từ một run bất kỳ
    run = runs / "r" / "kit-text-2.jsonl"
    assert apply_fix.main(["--round", "r", "--set", "kit-text", "--layers", "2", "--out", str(run), "--kit-dir", str(KIT)]) == 0
    assert score_fix.main(["--round", "r", "--run", str(run), "--runs-dir", str(runs), "--kit-dir", str(KIT)]) == 0
    report.main(["--round", "r", "--runs-dir", str(runs), "--out-dir", str(tmp_path / "md"), "--date", "2026-11-11",
                 "--ledger", str(tmp_path / "l.jsonl")])
    text = (tmp_path / "md" / "ket-qua-2026-11-11-r.md").read_text(encoding="utf-8")
    assert "Quét REPLACE_MIN" in text and "| 0.75 |" in text and "| 0.95 |" in text
    assert f"nhỏ nhất đạt mọi tiêu chí: {chosen:.2f}" in text
