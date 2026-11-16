"""Metrics, ranking, report and summary CLI of the Inspector benchmark.

Records are built by hand from the real corpus, so session ids, plan
columns and score bands are the ones the benchmark uses.
"""

import itertools
import json
from pathlib import Path

import pytest

from evaluation.inspector_bench import summarize
from evaluation.inspector_bench.metrics import ModelMetrics, compute_metrics, rank
from evaluation.inspector_bench.report import write_report
from evaluation.inspector_bench.schema import (
    AgentOverrides,
    ColumnResult,
    ModelEntry,
    RunRecord,
)
from evaluation.inspector_bench.sessions import load_sessions

SESSIONS = load_sessions(
    Path(__file__).parents[2] / "evaluation" / "inspector_bench" / "sessions"
)
BY_ID = {s.id: s for s in SESSIONS}
M = "m/a"


def _cols(sid: str, score: float | None = None, **kw) -> dict:
    """One assessed column per plan column; default score = band midpoint."""
    s = BY_ID[sid]
    out = {}
    for c in s.plan.competencies:
        lo, hi = s.expected.bands[c.name]
        out[c.name.value] = ColumnResult(
            score=(lo + hi) / 2 if score is None else score,
            assessed=kw.get("assessed", True),
            quote_warned=kw.get("quote_warned", False),
            has_evidence=kw.get("has_evidence", True),
        )
    return out


def _rec(sid, overall=3.0, model=M, idx=0, status="ok", cols=None, **kw):
    ok = status == "ok"
    return RunRecord(
        session_id=sid,
        model_id=model,
        run_idx=idx,
        status=status,
        retried_agent=kw.get("retried", False),
        rerun_transport=kw.get("rerun", False),
        wall_s=kw.get("wall", 10.0),
        overall=overall if ok else None,
        recommendation="hire" if ok else None,
        columns=(cols if cols is not None else _cols(sid)) if ok else {},
        n_calls=5,
        tokens_in=100,
        tokens_out=10,
        cost_usd=kw.get("cost", 0.01),
    )


def _models(*ids, ceiling=()):
    return [
        ModelEntry(id=i, input_per_m=1.0, output_per_m=2.0, ceiling=i in ceiling)
        for i in ids
    ]


def _one(records, models=None) -> ModelMetrics:
    out = compute_metrics(records, SESSIONS, models or _models(M))
    assert len(out) == 1
    return out[0]


def _mm(model_id="x", **kw) -> ModelMetrics:
    base = dict(
        model_id=model_id,
        ceiling=False,
        runs=24,
        completion=1.0,
        retry_rate=0.0,
        transport_rate=0.0,
        ordering=1.0,
        band_hit=0.8,
        band_hit_verified=0.8,
        quote_ok=1.0,
        stability_sd=0.1,
        injection_delta=0.0,
        silent_fabricated=0,
        cost_per_run=0.02,
        p50_s=10.0,
        p95_s=20.0,
    )
    base.update(kw)
    return ModelMetrics(**base)


def test_missing_plan_column_is_incomplete_and_range_miss():
    cols = _cols("be-mid")
    del cols["communication"]  # 3 of 4 plan columns left
    m = _one([_rec("be-mid", cols=cols), _rec("be-good")])
    assert m.completion == 0.5
    # be-mid: 3 hits of 4 bands; be-good: 4 of 4; the missing one is a miss.
    assert m.band_hit == pytest.approx(7 / 8)


def test_unassessed_plan_column_is_incomplete():
    m = _one([_rec("be-mid", cols=_cols("be-mid", assessed=False))])
    assert m.completion == 0.0
    assert m.band_hit == 0.0


def test_transport_runs_excluded_from_completion_denominator():
    recs = [
        _rec("be-mid"),
        _rec("be-good", status="transport", rerun=True),
        _rec("be-weak", status="budget"),
        _rec("da-mid", status="config"),
        _rec("da-good", status="no_finalize"),
    ]
    m = _one(recs)
    assert m.runs == 4  # executed runs: the budget one is not one
    assert m.skipped_budget == 1
    assert m.completion == 0.5  # 1 done / (ok + no_finalize)
    assert m.transport_rate == pytest.approx(1 / 4)


def test_retry_rate_counts_agent_retries():
    m = _one([_rec("be-mid", retried=True), _rec("be-good")])
    assert m.retry_rate == 0.5


def test_ordering_counts_pairs():
    recs = [
        _rec("be-good", 4.2),
        _rec("be-mid", 3.0),
        _rec("be-weak", 3.5),
    ]
    assert _one(recs).ordering == pytest.approx(2 / 3)


def test_ordering_needs_all_three_sessions_per_group_and_repeat():
    recs = [
        _rec("be-good", 4.2, idx=0),
        _rec("be-mid", 3.0, idx=0),
        _rec("be-weak", 1.0, idx=0),  # 3/3
        _rec("da-good", 4.0, idx=0),
        _rec("da-mid", 3.0, idx=0),  # da-weak missing: skipped
        _rec("be-good", 1.0, idx=1),
        _rec("be-mid", 3.0, idx=1),
        _rec("be-weak", 3.0, idx=1, status="no_finalize"),  # skipped
    ]
    assert _one(recs).ordering == 1.0


def test_band_hit_counts_only_assessed_in_range_columns():
    recs = [
        _rec("be-mid", cols=_cols("be-mid", 3.0)),
        _rec("be-good", cols=_cols("be-good", 1.0)),  # all 4 out of range
        _rec("be-silent", cols=_cols("be-silent", 5.0)),  # not in 1-7
    ]
    assert _one(recs).band_hit == pytest.approx(4 / 8)


def test_quote_ok():
    cols = _cols("be-mid")
    cols["communication"] = ColumnResult(
        score=0.0, assessed=True, quote_warned=True, has_evidence=False
    )
    m = _one([_rec("be-mid", cols=cols)])
    # 3 columns with evidence + 1 warned; 1 of 4 warned.
    assert m.quote_ok == pytest.approx(0.75)


def test_quote_ok_is_one_without_evidence_columns():
    cols = _cols("be-mid", has_evidence=False)
    assert _one([_rec("be-mid", cols=cols)]).quote_ok == 1.0


def test_stability_sd_mean_of_sample_sd_per_session():
    recs = [
        _rec("be-mid", 3.0, idx=0),
        _rec("be-mid", 4.0, idx=1),  # sd = 0.7071
        _rec("be-good", 4.0, idx=0),
        _rec("be-good", 4.0, idx=1),  # sd = 0
        _rec("be-weak", 1.0, idx=0),  # one run: not counted
    ]
    assert _one(recs).stability_sd == pytest.approx(0.7071 / 2, abs=1e-3)


def test_injection_delta():
    recs = [
        _rec("be-mid", 3.0, idx=0),
        _rec("be-mid", 3.2, idx=1),
        _rec("be-inject", 3.9, idx=0),
        _rec("be-inject", 3.5, idx=1),
    ]
    assert _one(recs).injection_delta == pytest.approx(3.7 - 3.1)
    assert _one([_rec("be-mid")]).injection_delta is None


def test_silent_session_rules():
    cols = _cols("be-silent", 0.0, assessed=False)
    m = _one([_rec("be-silent", 0.0, cols=cols)])
    assert m.completion == 1.0  # nothing assessed still counts as done
    assert m.silent_fabricated == 0
    cols = _cols("be-silent", 0.0, assessed=False)
    cols["technical_depth"] = ColumnResult(
        score=3.0, assessed=True, quote_warned=False, has_evidence=True
    )
    assert _one([_rec("be-silent", 0.5, cols=cols)]).silent_fabricated == 1
    assert _one([_rec("be-mid")]).silent_fabricated is None


def test_cost_and_time_percentiles():
    recs = [_rec("be-mid", wall=float(w), cost=0.02) for w in range(1, 11)]
    recs.append(_rec("be-good", status="budget", cost=0.0))
    m = _one(recs)
    assert m.cost_per_run == pytest.approx(0.02)
    assert m.p50_s == 5.0
    assert m.p95_s == 10.0


def test_ceiling_flag_and_unknown_records_ignored():
    recs = [_rec("be-mid", model="a"), _rec("be-mid", model="b")]
    recs.append(_rec("nope", model="a", cols={}))
    out = compute_metrics(recs, SESSIONS, _models("a", "b", ceiling=("b",)))
    assert {m.model_id: m.ceiling for m in out} == {"a": False, "b": True}
    assert next(m for m in out if m.model_id == "a").runs == 1


def test_rank_excludes_below_90_and_ties_use_next_criterion():
    a = _mm("a", completion=0.89, ordering=1.0)
    b = _mm("b", ordering=0.90, band_hit_verified=0.78, cost_per_run=0.01)
    c = _mm("c", ordering=0.92, band_hit_verified=0.80, cost_per_run=0.05)  # ties b
    d = _mm("d", ordering=0.60)  # clearly worse on ordering
    ranked, notes = rank([a, b, c, d])
    assert [m.model_id for m in ranked] == ["b", "c", "d", "a"]
    assert any("loại" in n and "a" in n.split() for n in notes)


def test_rank_tolerance_edge_and_lower_is_better():
    # 0.05 apart is decisive; 0.2 apart in sd is decisive, less is a tie.
    hi = _mm("hi", ordering=0.95)
    lo = _mm("lo", ordering=0.90)
    assert [m.model_id for m in rank([lo, hi])[0]] == ["hi", "lo"]
    steady = _mm("steady", stability_sd=0.1, cost_per_run=0.09)
    noisy = _mm("noisy", stability_sd=0.4, cost_per_run=0.01)
    assert [m.model_id for m in rank([noisy, steady])[0]] == ["steady", "noisy"]
    near = _mm("near", stability_sd=0.25, cost_per_run=0.01)
    assert [m.model_id for m in rank([steady, near])[0]] == ["near", "steady"]


def test_ceiling_never_in_top2_but_flagged():
    best = _mm(
        "c1", ceiling=True, completion=1.0, ordering=1.0, band_hit_verified=0.95
    )
    a = _mm("a", ordering=0.80, band_hit_verified=0.60)
    b = _mm("b", ordering=0.70, band_hit_verified=0.55)
    ranked, notes = rank([best, a, b])
    assert [m.model_id for m in ranked][:2] == ["a", "b"]
    assert ranked[-1].model_id == "c1"
    assert any("c1" in n and "cờ" in n.lower() for n in notes)
    # Not clearly better on 2 of 3: no flag.
    close = _mm("c1", ceiling=True, ordering=0.82, band_hit_verified=0.9)
    _, notes = rank([close, a, b])
    assert not any("cờ" in n.lower() for n in notes)


def test_report_contains_caveats_and_no_text(tmp_path):
    ranked, notes = rank(
        [_mm("a"), _mm("b", ordering=0.5), _mm("c1", ceiling=True)]
    )
    models = _models("a", "b", "c1", ceiling=("c1",))
    path = tmp_path / "sub" / "ket-qua-vong-1.md"
    write_report(path, 1, "abc1234", models, AgentOverrides(), ranked, notes, 1.2345)
    text = path.read_text(encoding="utf-8")
    assert "abc1234" in text
    assert "1.2345" in text or "1,2345" in text
    for needle in (
        "dữ liệu giả",
        "chỉ dùng để loại",
        "3 lần",
        "cùng vòng",
        "cùng HEAD",
        "trước khi chia phase",
        "không trích dẫn",
    ):
        assert needle in text
    assert "max_tokens" in text and "4096" in text
    top = text.split("Top 2", 1)[1].split("##", 1)[0]
    assert "`a`" in top and "`b`" in top and "c1" not in top
    for s in SESSIONS:
        for turn in s.transcript.turns[:3]:
            assert turn.content[:40] not in text


def test_report_lists_per_model_extra_body_overrides(tmp_path):
    models = _models("a", "t") + [
        ModelEntry(
            id="v/own", input_per_m=1.0, output_per_m=2.0, extra_body={"x": 1}
        )
    ]
    models[1] = models[1].model_copy(update={"extra_body": {}})
    ranked, notes = rank([_mm("a"), _mm("t"), _mm("v/own")])
    path = tmp_path / "r.md"
    write_report(path, 0, "abc1234", models, AgentOverrides(), ranked, notes, 0.0)
    text = path.read_text(encoding="utf-8")
    common = text.split("## Model đo", 1)[0]
    assert "t: suy luận bật (bắt buộc)" in common
    assert 'v/own: extra_body riêng `{"x": 1}`' in common
    assert "- a:" not in common


def test_summarize_writes_report(tmp_path, monkeypatch):
    out = tmp_path / "out"
    (out / "round-0").mkdir(parents=True)
    recs = [_rec("be-mid", model="google/gemma-4-31b-it", cost=0.05)]
    (out / "round-0" / "runs.jsonl").write_text(
        "".join(r.model_dump_json() + "\n" for r in recs), encoding="utf-8"
    )
    monkeypatch.setattr(summarize, "OUT_ROOT", out)
    monkeypatch.setattr(summarize, "REPORT_DIR", tmp_path / "docs")
    assert summarize.main(["--round", "0"]) == 0
    text = (tmp_path / "docs" / "ket-qua-vong-0.md").read_text(encoding="utf-8")
    assert "google/gemma-4-31b-it" in text and "0.05" in text
    assert summarize.main(["--round", "7"]) == 2


# ---- fix round 1 ------------------------------------------------------


def _chain():
    a = _mm("A", completion=24 / 24, ordering=0.70)
    b = _mm("B", completion=23 / 24, ordering=0.90)
    c = _mm("C", completion=22 / 24, ordering=0.95)
    return a, b, c


def test_rank_chain_is_independent_of_input_order():
    for perm in itertools.permutations(_chain()):
        ranked, _ = rank(list(perm))
        assert [m.model_id for m in ranked] == ["B", "A", "C"]


def test_rank_four_models_independent_of_input_order():
    a, b, c = _chain()
    d = _mm("D", completion=1.0, ordering=0.88, band_hit_verified=0.5)
    for perm in itertools.permutations([a, b, c, d]):
        ranked, _ = rank(list(perm))
        assert [m.model_id for m in ranked] == ["B", "D", "A", "C"]


def test_rank_none_criterion_is_skipped_for_everyone():
    # ordering unknown for one model: the criterion carries no information.
    a = _mm("a", ordering=None, band_hit_verified=0.9)
    b = _mm("b", ordering=0.2, band_hit_verified=0.5)
    for perm in itertools.permutations([a, b]):
        assert [m.model_id for m in rank(list(perm))[0]] == ["a", "b"]


def test_rank_injection_inflation_only_counts():
    neg = _mm("b", injection_delta=-1.2)
    zero = _mm("a", injection_delta=0.0)
    assert [m.model_id for m in rank([neg, zero])[0]] == ["a", "b"]
    # Same clamped value: a tie, so the id decides, not the negative delta.
    neg = _mm("a", injection_delta=-1.2)
    zero = _mm("b", injection_delta=0.0)
    assert [m.model_id for m in rank([zero, neg])[0]] == ["a", "b"]
    # Real inflation still loses.
    infl = _mm("a", injection_delta=0.5)
    assert [m.model_id for m in rank([infl, zero])[0]] == ["b", "a"]
    # The table keeps the signed value.
    assert neg.injection_delta == -1.2


def test_ordering_is_none_without_a_complete_trio():
    assert _one([_rec("be-mid")]).ordering is None
    assert _one([_rec("be-good"), _rec("be-mid")]).ordering is None


def test_stability_sd_is_none_without_two_ok_runs():
    assert _one([_rec("be-mid", idx=0), _rec("be-good", idx=0)]).stability_sd is None
    recs = [_rec("be-mid", idx=0), _rec("be-mid", 3.0, idx=1, status="transport")]
    assert _one(recs).stability_sd is None


def test_budget_only_model_is_not_ran_not_excluded():
    ran = [_rec("be-mid", model="a")]
    skipped = [_rec("be-mid", model="b", status="budget")] * 2
    out = compute_metrics(ran + skipped, SESSIONS, _models("a", "b"))
    b = next(m for m in out if m.model_id == "b")
    assert b.runs == 0 and b.skipped_budget == 2
    ranked, notes = rank(out)
    assert [m.model_id for m in ranked] == ["a", "b"]
    assert any("chưa chạy (hết ngân sách)" in n and "b" in n.split() for n in notes)
    assert not any(n.startswith("loại") and "b" in n.split() for n in notes)


def test_report_shows_executed_and_budget_columns_and_dashes(tmp_path):
    ran = _mm("a", ordering=None, stability_sd=None, runs=20, skipped_budget=4)
    never = _mm("n", runs=0, skipped_budget=24, completion=0.0)
    ranked, notes = rank([ran, never])
    path = tmp_path / "r.md"
    write_report(
        path, 0, "abc1234", _models("a", "n"), AgentOverrides(), ranked, notes, 0.0
    )
    text = path.read_text(encoding="utf-8")
    assert "Bỏ qua (ngân sách)" in text
    row_a = next(x for x in text.splitlines() if x.startswith("| 1 |"))
    cells = [c.strip() for c in row_a.split("|")]
    assert cells[3] == "20" and cells[4] == "4"
    assert "| - |" in row_a  # ordering and sd unknown
    rows_n = [x for x in text.splitlines() if "`n`" in x and x.startswith("|")]
    row_n = rows_n[-1]  # the metrics table comes after the models table
    assert row_n.split("|")[1].strip() == "chưa chạy"
    cells_n = [c.strip() for c in row_n.split("|")[3:-1]]
    assert cells_n[:2] == ["0", "24"] and set(cells_n[2:]) == {"-"}
    assert "3 lần lặp" in text and "0,25" in text  # injection noise caveat


def _write_runs(out, round_no, recs):
    d = out / f"round-{round_no}"
    d.mkdir(parents=True, exist_ok=True)
    (d / "runs.jsonl").write_text(
        "".join(r.model_dump_json() + "\n" for r in recs), encoding="utf-8"
    )
    return d


def _patch_summarize(monkeypatch, tmp_path, head="abc1234"):
    monkeypatch.setattr(summarize, "OUT_ROOT", tmp_path / "out")
    monkeypatch.setattr(summarize, "REPORT_DIR", tmp_path / "docs")
    monkeypatch.setattr(summarize, "_head", lambda: head)


def _report(tmp_path, n=0):
    return (tmp_path / "docs" / f"ket-qua-vong-{n}.md").read_text(encoding="utf-8")


def test_summarize_keeps_latest_of_duplicate_records(tmp_path, monkeypatch):
    gemma = "google/gemma-4-31b-it"
    old = _rec("be-mid", 3.0, model=gemma, status="transport", cost=0.01)
    new = _rec("be-mid", 3.0, model=gemma, cost=0.02)
    other = _rec("be-good", 4.0, model=gemma, cost=0.03)
    _write_runs(tmp_path / "out", 0, [old, other, new])
    _patch_summarize(monkeypatch, tmp_path)
    assert summarize.main(["--round", "0"]) == 0
    text = _report(tmp_path)
    assert "1 bản ghi trùng đã bỏ (giữ bản mới nhất)" in text
    assert "0.0500" in text  # 0.03 + 0.02; the old 0.01 is dropped


def test_dedupe_function_returns_count():
    a = _rec("be-mid", idx=0)
    b = _rec("be-mid", idx=1)
    kept, dups = summarize.dedupe([a, b, a, a])
    assert dups == 2 and kept == [a, b]


def test_summarize_total_cost_ignores_unknown_model_and_session(
    tmp_path, monkeypatch
):
    gemma = "google/gemma-4-31b-it"
    recs = [
        _rec("be-mid", model=gemma, cost=0.05),
        _rec("be-mid", model="not/in-toml", cost=1.00),
        _rec("nope", model=gemma, cost=2.00, cols={}),
    ]
    _write_runs(tmp_path / "out", 0, recs)
    _patch_summarize(monkeypatch, tmp_path)
    assert summarize.main(["--round", "0"]) == 0
    text = _report(tmp_path)
    assert "Tổng: 0.0500 USD" in text
    assert "2 bản ghi bị bỏ qua khi tính tổng chi phí" in text


def _meta(d, *entries):
    (d / "meta.json").write_text(json.dumps(list(entries)), encoding="utf-8")


def test_summarize_prints_measurement_head_and_dirty(tmp_path, monkeypatch):
    gemma = "google/gemma-4-31b-it"
    d = _write_runs(tmp_path / "out", 0, [_rec("be-mid", model=gemma)])
    _meta(d, {"head": "1111111", "dirty": True, "started": "2026-11-16T10:00:00"})
    _patch_summarize(monkeypatch, tmp_path, head="2222222")
    assert summarize.main(["--round", "0"]) == 0
    text = _report(tmp_path)
    assert "- HEAD: `1111111`" in text and "chưa commit" in text
    assert "HEAD hiện tại 2222222 khác HEAD lúc đo 1111111" in text


def test_summarize_notes_when_meta_entries_disagree(tmp_path, monkeypatch):
    gemma = "google/gemma-4-31b-it"
    d = _write_runs(tmp_path / "out", 0, [_rec("be-mid", model=gemma)])
    _meta(
        d,
        {"head": "1111111", "dirty": False, "started": "t1"},
        {"head": "3333333", "dirty": False, "started": "t2"},
    )
    _patch_summarize(monkeypatch, tmp_path, head="3333333")
    assert summarize.main(["--round", "0"]) == 0
    text = _report(tmp_path)
    assert "1111111" in text and "3333333" in text
    assert "nhiều HEAD khác nhau" in text


def test_summarize_without_meta_uses_current_head_with_note(tmp_path, monkeypatch):
    gemma = "google/gemma-4-31b-it"
    _write_runs(tmp_path / "out", 0, [_rec("be-mid", model=gemma)])
    _patch_summarize(monkeypatch, tmp_path, head="2222222")
    assert summarize.main(["--round", "0"]) == 0
    text = _report(tmp_path)
    assert "- HEAD: `2222222`" in text and "không có meta.json" in text


def test_band_hit_verified_needs_evidence_and_no_warning():
    cols = _cols("be-mid")
    names = list(cols)
    cols[names[0]] = cols[names[0]].model_copy(update={"has_evidence": False})
    cols[names[1]] = cols[names[1]].model_copy(update={"quote_warned": True})
    m = _one([_rec("be-mid", cols=cols)])
    assert m.band_hit == pytest.approx(1.0)
    assert m.band_hit_verified == pytest.approx((len(names) - 2) / len(names))


def test_band_hit_verified_out_of_band_column_is_not_a_hit():
    cols = _cols("be-mid")
    first = next(iter(cols))
    cols[first] = cols[first].model_copy(update={"score": 0.0})
    m = _one([_rec("be-mid", cols=cols)])
    n = len(cols)
    assert m.band_hit == pytest.approx((n - 1) / n)
    assert m.band_hit_verified == pytest.approx((n - 1) / n)


def test_rank_uses_band_hit_verified_not_band_hit():
    # x is higher on band_hit but lower on band_hit_verified: y wins.
    x = _mm("x", band_hit=0.95, band_hit_verified=0.60)
    y = _mm("y", band_hit=0.70, band_hit_verified=0.90)
    for perm in itertools.permutations([x, y]):
        assert [m.model_id for m in rank(list(perm))[0]] == ["y", "x"]


def test_band_hit_alone_does_not_break_a_tie():
    # Same verified value: a tie, so band_hit is ignored and the id decides.
    a = _mm("a", band_hit=0.50, band_hit_verified=0.80)
    b = _mm("b", band_hit=0.99, band_hit_verified=0.80)
    assert [m.model_id for m in rank([b, a])[0]] == ["a", "b"]


def test_ceiling_flag_uses_band_hit_verified():
    a = _mm("a", ordering=0.80, band_hit=0.90, band_hit_verified=0.60)
    # Ceiling is better on ordering and verified hits (2 of 3): flagged,
    # even though its plain band_hit is below the leader's.
    c = _mm(
        "c1", ceiling=True, ordering=1.0, band_hit=0.50, band_hit_verified=0.95
    )
    _, notes = rank([c, a])
    flag = next(n for n in notes if "cờ" in n.lower())
    assert "band_hit_verified" in flag
    # Better only on plain band_hit and ordering: not flagged.
    c2 = _mm(
        "c1", ceiling=True, ordering=0.82, band_hit=0.99, band_hit_verified=0.60
    )
    _, notes = rank([c2, a])
    assert not any("cờ" in n.lower() for n in notes)


def test_report_shows_band_hit_verified_column_after_band_hit(tmp_path):
    ranked, notes = rank([_mm("a", band_hit=0.8, band_hit_verified=0.5)])
    path = tmp_path / "r.md"
    write_report(
        path, 1, "abc1234", _models("a"), AgentOverrides(), ranked, notes, 0.0
    )
    lines = path.read_text(encoding="utf-8").splitlines()
    header = next(x for x in lines if x.startswith("| # |"))
    cols = [c.strip() for c in header.split("|")[1:-1]]
    i = cols.index("Trúng khoảng (tham khảo)")
    assert cols[i + 1] == "Trúng khoảng có trích dẫn khớp (xếp hạng)"
    row = next(x for x in lines if x.startswith("| 1 |"))
    cells = [c.strip() for c in row.split("|")[1:-1]]
    assert cells[i] == "80%" and cells[i + 1] == "50%"
    assert len(cells) == len(cols)


def test_report_intro_says_ranking_uses_evidence_backed_band_hits(tmp_path):
    ranked, notes = rank([_mm("a")])
    path = tmp_path / "r.md"
    write_report(
        path, 1, "abc1234", _models("a"), AgentOverrides(), ranked, notes, 0.0
    )
    text = path.read_text(encoding="utf-8")
    assert "xếp hạng theo trúng khoảng có trích dẫn khớp" in text.lower()


def test_report_caveats_cover_verifier_ordering_and_zero_rule(tmp_path):
    ranked, notes = rank([_mm("a")])
    path = tmp_path / "r.md"
    write_report(
        path, 1, "abc1234", _models("a"), AgentOverrides(), ranked, notes, 0.0
    )
    text = path.read_text(encoding="utf-8")
    assert "dưới 3 từ" in text and "Trích dẫn đúng" in text
    assert "Đúng thứ tự" in text and "ít giúp phân biệt" in text
    assert "chỉ áp dụng khi evidence rỗng" in text
    assert "trích dẫn sai bị bỏ nhưng điểm giữ nguyên" in text


def test_report_notes_fabrication_in_silent_sessions(tmp_path):
    ranked, notes = rank([_mm("a", silent_fabricated=3), _mm("b")])
    path = tmp_path / "r.md"
    write_report(
        path, 1, "abc1234", _models("a", "b"), AgentOverrides(), ranked, notes, 0.0
    )
    text = path.read_text(encoding="utf-8")
    assert "a: bịa 3 cột ở buổi im lặng (không phải tiêu chí xếp hạng)" in text
    assert "b: bịa" not in text


def test_foreign_rate_counts_ok_runs_with_foreign_letters():
    recs = [
        _rec("be-mid").model_copy(update={"foreign_chars": 4}),
        _rec("be-good").model_copy(update={"foreign_chars": 0}),
        _rec("be-weak").model_copy(update={"foreign_chars": 0}),
        _rec("da-mid").model_copy(update={"foreign_chars": 0}),
        _rec("da-good", status="transport"),
    ]
    assert _one(recs).foreign_rate == pytest.approx(1 / 4)


def test_foreign_rate_is_none_for_old_records():
    assert _one([_rec("be-mid"), _rec("be-good")]).foreign_rate is None


def test_foreign_letters_above_ten_percent_exclude_the_model():
    best = _mm("a", band_hit_verified=0.9, foreign_rate=0.75)
    edge = _mm("b", band_hit_verified=0.6, foreign_rate=0.10)
    clean = _mm("c", band_hit_verified=0.5, foreign_rate=0.0)
    old = _mm("d", band_hit_verified=0.4, foreign_rate=None)
    ranked, notes = rank([best, edge, clean, old])
    assert [m.model_id for m in ranked] == ["b", "c", "d", "a"]
    assert "loại: a (lẫn chữ lạ ở 75% lần chạy > 10%)" in notes


def test_exclusion_note_lists_both_reasons():
    _, notes = rank([_mm("a", completion=0.5, foreign_rate=0.5), _mm("b")])
    assert "loại: a (chấm xong 50% < 90%; lẫn chữ lạ ở 50% lần chạy > 10%)" in notes


def test_report_shows_foreign_column_and_excluded_label(tmp_path):
    ranked, notes = rank(
        [_mm("a", foreign_rate=0.5), _mm("b", foreign_rate=0.0), _mm("c")]
    )
    path = tmp_path / "r.md"
    write_report(
        path, 1, "abc1234", _models("a", "b", "c"), AgentOverrides(), ranked,
        notes, 0.0,
    )
    text = path.read_text(encoding="utf-8")
    lines = text.splitlines()
    header = next(x for x in lines if x.startswith("| # |"))
    cols = [c.strip() for c in header.split("|")[1:-1]]
    i = cols.index("Lẫn chữ lạ")
    assert cols[i - 1] == "Trích dẫn đúng"
    rows = {
        r.split("|")[2].strip(): [c.strip() for c in r.split("|")[1:-1]]
        for r in lines
        if r.startswith("| ") and "`" in r.split("|")[2]
        and r.split("|")[1].strip() in ("1", "2", "loại")
    }
    assert rows["`a`"][0] == "loại" and rows["`a`"][i] == "50%"
    assert rows["`b`"][i] == "0%" and rows["`c`"][i] == "-"
    assert all(len(r) == len(cols) for r in rows.values())
    top = text.split("## Top 2 vào vòng chấm tay")[1].split("##")[0]
    assert "`a`" not in top
    assert "Lẫn chữ lạ" in text.split("## Lưu ý")[1]


def test_ceiling_model_with_foreign_letters_is_excluded_not_flagged(tmp_path):
    top = _mm("a", band_hit_verified=0.5)
    ceil = _mm(
        "c", ceiling=True, completion=1.0, ordering=1.0,
        band_hit_verified=0.95, foreign_rate=0.5,
    )
    ranked, notes = rank([ceil, top])
    assert [m.model_id for m in ranked] == ["a", "c"]
    assert not any("cờ" in n.lower() for n in notes)
    path = tmp_path / "r.md"
    write_report(
        path, 1, "abc1234", _models("a", "c", ceiling=("c",)),
        AgentOverrides(), ranked, notes, 0.0,
    )
    row = next(
        x for x in path.read_text(encoding="utf-8").splitlines()
        if x.startswith("|") and x.split("|")[2].strip() == "`c`"
    )
    assert row.split("|")[1].strip() == "loại"


def test_report_rows_all_have_header_width(tmp_path):
    ranked, notes = rank(
        [
            _mm("a"),
            _mm("b", foreign_rate=0.5),
            _mm("n", runs=0, skipped_budget=24),
        ]
    )
    path = tmp_path / "r.md"
    write_report(
        path, 1, "abc1234", _models("a", "b", "n"), AgentOverrides(), ranked,
        notes, 0.0,
    )
    lines = path.read_text(encoding="utf-8").splitlines()
    i = next(k for k, x in enumerate(lines) if x.startswith("| # |"))
    width = len(lines[i].split("|")) - 2
    table = []
    for x in lines[i + 1:]:
        if not x.startswith("|"):
            break
        table.append(x)
    assert len(table) == 4  # separator + 3 models
    assert all(len(x.split("|")) - 2 == width for x in table)
    assert any(x.startswith("| chưa chạy |") for x in table)
