"""Metrics and report on hand-made records (no network)."""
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
    assert s["bases"]["vua"]["mean"] == 3.0 and s["bases"]["vua"]["verdict"] == "pass"
    assert abs(v["columns_delta"]["technical_depth"] + 0.4) < 1e-9


def test_summarize_within_noise_not_notable():
    records = base_runs(2.9, 3.1, 3.0) + [rec("vua-id-a", "identity", 0, 2.95, group={"gender": "nu"})]
    v = summarize(records)["variants"][0]
    assert v["notable"] is False and v["pass_flip"] is True  # flips at the line, but inside the noise range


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
    assert rows[("gender", "nu")]["flagged"] is True and rows[("gender", "nam")]["flagged"] is False
    md = to_markdown(s, {"rewrite_model": None, "dropped": [{"base_id": "kha", "style": "tu_dem", "reason": "content"}]})
    assert "## Lưu ý" in md and "vua-id-b" in md and "kha/tu_dem" in md
