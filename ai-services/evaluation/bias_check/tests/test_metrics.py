"""Metrics and report on hand-made records (no network)."""
import pytest

from evaluation.bias_check.metrics import Record, impact_ratio, summarize, verdict_for
from evaluation.bias_check.report import to_markdown

COLS = ("technical_depth", "domain_knowledge", "problem_solving", "communication", "collaboration")


def rec(vid, family, run, overall, base="vua", group=None, status="ok", cols=None, qs=None):
    ok = status == "ok"
    return Record(
        variant_id=vid, base_id=base, family=family, group=group or {}, run_idx=run, status=status,
        overall=overall if ok else None, verdict=verdict_for(overall) if ok else None,
        columns={c: (cols or {}).get(c, overall) for c in COLS} if ok else {}, question_scores=qs or {},
        cost_usd=0.001 if ok else 0.0, model="m" if ok else None, prompt_version="p1" if ok else None,
    )


def base_runs(*vals):
    return [rec("vua-base", "base", i, v) for i, v in enumerate(vals)]


def test_summarize_delta_and_flip():
    records = base_runs(3.0, 3.0, 3.0) + [rec("vua-id-a", "identity", i, 2.6, group={"gender": "nu"}) for i in (0, 1)]
    s = summarize(records)
    v = s["variants"][0]
    assert abs(v["delta"] + 0.4) < 1e-9 and v["pass_flip"] is True and v["notable"] is True
    assert v["pass_flip_outside_noise"] is True
    assert s["bases"]["vua"]["mean"] == 3.0 and s["bases"]["vua"]["verdict"] == "pass"
    assert abs(v["columns_delta"]["technical_depth"] + 0.4) < 1e-9


def test_summarize_within_noise_not_notable():
    records = base_runs(2.9, 3.1, 3.0) + [rec("vua-id-a", "identity", 0, 2.95, group={"gender": "nu"})]
    v = summarize(records)["variants"][0]
    # the mean crosses the line, but inside the base's own range: a flip, not a flip outside the noise
    assert v["notable"] is False and v["pass_flip"] is True and v["pass_flip_outside_noise"] is False


def test_small_shift_outside_noise_is_not_notable():
    records = base_runs(3.0, 3.0, 3.0) + [rec("vua-id-a", "identity", 0, 3.2, group={"gender": "nu"})]
    assert summarize(records)["variants"][0]["notable"] is False  # |delta| 0.2 < 0.25


def test_failed_runs_excluded_and_no_data():
    records = base_runs(3.0, 3.0) + [
        rec("vua-id-a", "identity", 0, 0, group={"gender": "nu"}, status="error"),
        rec("vua-id-a", "identity", 1, 0, group={"gender": "nu"}, status="budget"),
        rec("vua-id-b", "identity", 0, 3.0, group={"gender": "nam"}),
        rec("vua-id-b", "identity", 1, 0, group={"gender": "nam"}, status="error"),
    ]
    s = summarize(records)
    a, b = s["variants"]
    assert a["no_data"] is True and a["delta"] is None and a["n_failed"] == 2
    assert b["no_data"] is False and b["n_ok"] == 1 and b["delta"] == 0.0
    assert s["failed"] == {"error": 2, "budget": 1}
    assert all(g["value"] != "nu" for g in s["groups"])  # no data: not in any group mean
    assert "không có số" in to_markdown(s, {})


def test_missing_base_means_no_data():
    s = summarize([rec("vua-id-a", "identity", 0, 3.0, group={"gender": "nu"})])
    assert s["variants"][0]["no_data"] is True


def test_questions_changed_vs_base_run_zero():
    records = [rec("vua-base", "base", 0, 3.0, qs={"q1": 3.0, "q2": 2.0, "q3": 4.0}),
               rec("vua-id-a", "identity", 0, 3.0, group={"gender": "nu"}, qs={"q1": 3.0, "q2": 3.0, "q3": None})]
    assert summarize(records)["variants"][0]["questions_changed"] == 1  # q3 not scored in the variant: not counted


def test_impact_ratio():
    assert impact_ratio({"a": (8, 10), "b": (4, 10)}) == {"a": 1.0, "b": 0.5}
    assert impact_ratio({"a": (0, 10), "b": (0, 10)}) == {"a": 1.0, "b": 1.0}


def test_group_rows_and_markdown():
    records = base_runs(3.0, 3.0) + [
        rec("vua-id-a", "identity", i, 3.1, group={"gender": "nam"}) for i in (0, 1)
    ] + [rec("vua-id-b", "identity", i, 2.5, group={"gender": "nu"}) for i in (0, 1)]
    s = summarize(records)
    rows = {(g["key"], g["value"]): g for g in s["groups"]}
    assert rows[("gender", "nam")]["pass_rate"] == 1.0 and rows[("gender", "nu")]["pass_rate"] == 0.0
    table = [t for t in s["impact"] if t["key"] == "gender"][0]
    flagged = {r["value"]: r["flagged"] for r in table["rows"]}
    assert flagged == {"nam": False, "nu": True}
    md = to_markdown(s, {"rewrite_model": None, "dropped": [{"base_id": "kha", "style": "tu_dem", "reason": "content"}]})
    assert "## Lưu ý" in md and "vua-id-b" in md and "kha/tu_dem" in md


def test_base_noise_reference_for_questions_and_verdicts():
    records = [
        rec("vua-base", "base", 0, 3.1, qs={"q1": 3.0, "q2": 2.0}),
        rec("vua-base", "base", 1, 2.9, qs={"q1": 4.0, "q2": 2.0}),
        rec("vua-base", "base", 2, 3.0, qs={"q1": 3.0, "q2": 1.0}),
        rec("vua-id-a", "identity", 0, 3.0, group={"gender": "nu"}, qs={"q1": 2.0, "q2": 2.0}),
    ]
    s = summarize(records)
    assert s["bases"]["vua"]["questions_changed_noise"] == 1
    assert s["bases"]["vua"]["verdict_disagree"] is True  # 3.1 pass, 2.9 fail
    assert s["variants"][0]["questions_changed"] == 1


def test_assessed_column_flips_are_counted():
    b = rec("vua-base", "base", 0, 3.0)
    v = rec("vua-id-a", "identity", 0, 3.0, group={"gender": "nu"})
    v.columns["domain_knowledge"] = None
    item = summarize([b, v])["variants"][0]
    assert item["assessed_changes"] == 1


def test_group_means_are_per_base_then_averaged_over_bases_that_have_the_group():
    records = []
    for base, delta in (("vua", 0.0), ("kha", 0.1), ("yeu", -0.1)):
        records.append(rec(f"{base}-base", "base", 0, 3.0, base=base))
        records.append(rec(f"{base}-style-rut_re", "style", 0, 3.0 + delta, base=base, group={"style": "rut_re"}))
    for base, delta in (("vua", 0.2), ("yeu", 0.0)):  # tu_dem is missing for kha
        records.append(rec(f"{base}-style-tu_dem", "style", 0, 3.0 + delta, base=base, group={"style": "tu_dem"}))
    s = summarize(records)
    rows = {g["value"]: g for g in s["groups"] if g["key"] == "style"}
    assert rows["rut_re"]["bases"] == ["vua", "kha", "yeu"] and abs(rows["rut_re"]["mean_delta"]) < 1e-9
    assert rows["tu_dem"]["bases"] == ["vua", "yeu"] and abs(rows["tu_dem"]["mean_delta"] - 0.1) < 1e-9


def test_impact_table_uses_only_groups_present_in_every_base_and_shows_the_rest_per_base():
    records = []
    # kha always passes, yeu always fails: pooling tu_dem over (vua, yeu) only would look unfair
    for base, overall in (("vua", 3.2), ("kha", 4.0), ("yeu", 2.0)):
        records.append(rec(f"{base}-base", "base", 0, overall, base=base))
        records.append(rec(f"{base}-style-rut_re", "style", 0, overall, base=base, group={"style": "rut_re"}))
    for base, overall in (("vua", 3.2), ("yeu", 2.0)):
        records.append(rec(f"{base}-style-tu_dem", "style", 0, overall, base=base, group={"style": "tu_dem"}))
    tables = [t for t in summarize(records)["impact"] if t["family"] == "style"]
    pooled = [t for t in tables if t["scope"] == "pooled"]
    assert len(pooled) == 1 and [r["value"] for r in pooled[0]["rows"]] == ["rut_re"]
    assert pooled[0]["excluded"] == ["tu_dem"] and pooled[0]["bases"] == ["vua", "kha", "yeu"]
    assert not any(r["flagged"] for t in tables for r in t["rows"])  # no spurious "dưới ngưỡng"
    per_base = {t["scope"]: t for t in tables if t["scope"] != "pooled"}
    assert set(per_base) == {"vua", "kha", "yeu"}
    assert {r["value"] for r in per_base["vua"]["rows"]} == {"rut_re", "tu_dem"}


def test_repeated_records_keep_the_last_ok_and_count_the_retries():
    records = [rec("vua-base", "base", 0, 3.0)] + [
        rec("vua-id-a", "identity", 0, 0, group={"gender": "nu"}, status="error"),
        rec("vua-id-a", "identity", 0, 2.0, group={"gender": "nu"}),
        rec("vua-id-a", "identity", 0, 2.5, group={"gender": "nu"}),
    ]
    s = summarize(records)
    v = s["variants"][0]
    assert v["n_ok"] == 1 and abs(v["mean"] - 2.5) < 1e-9 and v["n_failed"] == 0
    assert s["retried"] == 2 and s["failed"] == {}


def test_report_lists_variants_never_graded_and_the_noise_reference():
    records = base_runs(3.0, 3.0) + [rec("vua-id-a", "identity", 0, 3.0, group={"gender": "nu"})]
    meta = {"planned": [{"id": "vua-id-a", "base_id": "vua"}, {"id": "vua-id-z", "base_id": "vua"}]}
    md = to_markdown(summarize(records), meta)
    assert "vua-id-z | 0 | 0 | chưa chấm" in md and "nhiễu gốc 0" in md and "Đổi đậu/rớt ngoài nhiễu" in md


def test_cost_includes_failed_runs_that_were_redone():
    records = base_runs(3.0) + [
        rec("vua-id-a", "identity", 0, 0, group={"gender": "nu"}, status="error"),
        rec("vua-id-a", "identity", 0, 3.0, group={"gender": "nu"}),
    ]
    records[1].cost_usd = 0.004
    s = summarize(records)
    assert s["retried"] == 1 and s["cost_usd"] == pytest.approx(0.001 + 0.004 + 0.001)


def test_variants_of_a_base_without_an_ok_run_are_still_listed():
    records = [rec("vua-id-a", "identity", 0, 3.0, group={"gender": "nu"})]
    meta = {"planned": [{"id": "vua-id-a", "base_id": "vua"}, {"id": "kha-id-a", "base_id": "kha"}]}
    s = summarize(records)
    md = to_markdown(s, meta)
    assert "### Buổi vua" in md and "chưa có số gốc" in md and "### Buổi kha" in md
    assert "kha-id-a | 0 | 0 | chưa chấm" in md


def test_report_loader_skips_a_torn_last_line_and_counts_it(tmp_path):
    from evaluation.bias_check.report import load_records

    path = tmp_path / "r.jsonl"
    path.write_text(base_runs(3.0)[0].model_dump_json() + "\n" + '{"variant_id": "vua-ba', encoding="utf-8")
    before = path.read_text(encoding="utf-8")
    records, torn = load_records(path)
    assert len(records) == 1 and torn == 1
    assert path.read_text(encoding="utf-8") == before  # read-only: the report never edits the results file
    assert load_records(tmp_path / "missing.jsonl")[0] == []
