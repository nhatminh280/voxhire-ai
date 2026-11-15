"""Metrics, ranking, report and summary CLI of the Inspector benchmark.

Records are built by hand from the real corpus, so session ids, plan
columns and score bands are the ones the benchmark uses.
"""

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
    assert m.runs == 5
    assert m.completion == 0.5  # 1 done / (ok + no_finalize)
    assert m.transport_rate == pytest.approx(1 / 5)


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
    b = _mm("b", ordering=0.90, band_hit=0.78, cost_per_run=0.01)
    c = _mm("c", ordering=0.92, band_hit=0.80, cost_per_run=0.05)  # ties b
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
    best = _mm("c1", ceiling=True, completion=1.0, ordering=1.0, band_hit=0.95)
    a = _mm("a", ordering=0.80, band_hit=0.60)
    b = _mm("b", ordering=0.70, band_hit=0.55)
    ranked, notes = rank([best, a, b])
    assert [m.model_id for m in ranked][:2] == ["a", "b"]
    assert ranked[-1].model_id == "c1"
    assert any("c1" in n and "cờ" in n.lower() for n in notes)
    # Not clearly better on 2 of 3: no flag.
    close = _mm("c1", ceiling=True, ordering=0.82, band_hit=0.9)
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
