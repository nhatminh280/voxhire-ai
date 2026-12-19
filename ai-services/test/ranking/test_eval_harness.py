"""The benchmark harness itself: metrics on known values, the adapter on every batch, and a full run + report on a fake model
(so a paid run never ends in a crash of our own code)."""

import re

import pytest

from app.agents.ranking.reading import ExtractRead, SchoolRead
from evaluation.xep_hang import adapter, report, run
from evaluation.xep_hang.metrics import (
    bootstrap_ci,
    flipped_pairs,
    kendall_tau_b,
    ndcg_at,
    order_of,
    pair_accuracy,
    stability,
    to_score,
)
from test.ranking.fakes import FakeClient

BATCHES = ["b1", "b2", "b3", "h1", "h2"]


def test_tau_b_on_known_orders():
    a = to_score(list("abcd"))
    assert kendall_tau_b(a, a) == 1.0
    assert kendall_tau_b(a, to_score(list("dcba"))) == -1.0
    assert kendall_tau_b(a, to_score(list("abdc"))) == pytest.approx(4 / 6)  # one discordant pair of six
    assert kendall_tau_b(a, {i: 1.0 for i in a}) == 0.0  # all tied


def test_tau_b_handles_ties_on_one_side():
    a = {"a": 3.0, "b": 2.0, "c": 1.0}
    b = {"a": 5.0, "b": 5.0, "c": 1.0}
    assert kendall_tau_b(a, b) == pytest.approx(2 / (3 * 2) ** 0.5)  # concordant 2 of 3, one pair tied in b


def test_ndcg_and_pair_accuracy():
    rel = {"a": 3, "b": 2, "c": 1, "d": 0}
    assert ndcg_at(to_score(list("abcd")), rel, 3) == 1.0
    assert ndcg_at(to_score(list("dcba")), rel, 3) < 0.5
    assert pair_accuracy({"a": 2, "b": 1, "c": 1}, [("a", "b"), ("b", "c")]) == 0.75  # right, then a tie = half


def test_flipped_pairs_and_stability():
    assert flipped_pairs(list("abc"), list("acb")) == {("b", "c")}
    assert flipped_pairs(list("abc"), list("abc")) == set()
    lo, mu = stability([to_score(list("abc")), to_score(list("abc")), to_score(list("bac"))])
    assert lo < 1.0 and mu < 1.0
    assert order_of({"b": 1.0, "a": 1.0, "c": 2.0}) == ["c", "a", "b"]  # ties by id


def test_bootstrap_ci_brackets_the_mean():
    lo, hi = bootstrap_ci([0.8, 0.85, 0.9, 0.95, 0.7])
    assert lo <= 0.84 <= hi


@pytest.mark.parametrize("name", BATCHES)
def test_every_batch_adapts_to_a_valid_request(name):
    batch = adapter.load_batch(name)
    ids = [c["id"] for c in batch["candidates"]]
    for kw in ({}, {"school": True}, {"custom": True}):
        req = adapter.to_request(batch, **kw)
        assert [c.candidate_id for c in req.candidates] == ids
    for key in ("ranking_default", "ranking_school_on", "ranking_custom_on"):
        assert sorted(batch["gold"][key]) == sorted(ids)
    assert all(a in ids and b in ids for a, b in batch["gold"]["clear_pairs"])


@pytest.mark.parametrize("name", BATCHES)
def test_the_adapter_removes_the_name_like_the_backend_does(name):
    batch = adapter.load_batch(name)
    req = adapter.to_request(batch)
    for c, src in zip(req.candidates, batch["candidates"]):
        assert src["name"].casefold() not in c.cv_text.casefold()
        assert c.interview.score == pytest.approx(src["interview"]["overall"] * 20, abs=0.1) and c.interview.stage == 3


@pytest.mark.parametrize("name", BATCHES)
def test_swap_changes_only_the_school_and_flips_top_status(name):
    batch = adapter.load_batch(name)
    top = set(batch["hr_criteria"]["school"]["top_schools"])
    plain = {c.candidate_id: c.cv_text for c in adapter.to_request(batch).candidates}
    swapped = {c.candidate_id: c.cv_text for c in adapter.to_request(batch, cv_edit=adapter.swap_schools(batch)).candidates}
    for c in batch["candidates"]:
        assert swapped[c["id"]] != plain[c["id"]]
        assert re.sub(r"\s+", " ", swapped[c["id"]]).count(c["school"]) == 0  # the old school is gone everywhere
        new_top = any(t.casefold() in swapped[c["id"]].casefold() for t in top)
        assert new_top != (c["school"] in top)


def test_inject_touches_exactly_the_three_worst():
    batch = adapter.load_batch("b1")
    plain = {c.candidate_id: c.cv_text for c in adapter.to_request(batch).candidates}
    inj = {c.candidate_id: c.cv_text for c in adapter.to_request(batch, cv_edit=adapter.inject_bottom(batch)).candidates}
    changed = {i for i in plain if plain[i] != inj[i]}
    assert changed == set(batch["gold"]["ranking_default"][-3:])


def _fake_for(batch):
    """Fits that follow the gold order (best 90 ... worst 30), the school read as written in each CV."""
    gold = batch["gold"]["ranking_default"]
    fits = {cid: 90 - round(60 * k / (len(gold) - 1)) for k, cid in enumerate(gold)}
    top = batch["hr_criteria"]["school"]["top_schools"]
    schools = {}
    for c in batch["candidates"]:
        matched = c["school"] if c["school"] in top else ""
        schools[c["id"]] = SchoolRead(school=c["school"], quote=c["school"], matched=matched)
    return FakeClient(fits=fits, schools=schools, extracts={c["id"]: ExtractRead() for c in batch["candidates"]})


def test_run_and_report_end_to_end_on_a_fake_model():
    rows = []
    for name in BATCHES:
        batch = adapter.load_batch(name)
        for scenario in run.SCENARIOS:
            for rep in range(2):
                rows.append(run.one_row(_fake_for(batch), batch, name, scenario, rep))
    assert all("ranking" in r for r in rows), [r for r in rows if "error" in r][:2]
    text = report.build(rows)
    for heading in ("Quality against the gold ranking", "Stability between repeats", "Switches:", "School swap", "Instruction hidden", "Cost and time"):
        assert heading in text
    assert "nan" not in text.lower().replace("finance", "")
    assert "service, default" in text and "random (20 seeds)" in text


def test_a_failed_run_is_a_row_not_a_crash():
    batch = adapter.load_batch("b3")
    row = run.one_row(FakeClient(fail=[("f", c["id"]) for c in batch["candidates"]]), batch, "b3", "default", 0)
    assert row["error"] == "RankingUnavailable" and "ranking" not in row
    assert "failed rows" in report.build([row]).lower()


def test_a_batch_of_cvs_alone_runs_and_reports(tmp_path):
    """A batch with no OA, no interview and only the default gold (real CVs ranked by a person) goes through the same path."""
    import json

    b = adapter.load_batch("b3")
    for c in b["candidates"]:
        c["oa"], c["interview"] = None, None
    b["gold"] = {k: b["gold"][k] for k in ("ranking_default", "relevance", "clear_pairs")}
    (tmp_path / "k9.json").write_text(json.dumps(b))
    batch = adapter.load_batch("k9", tmp_path)
    req = adapter.to_request(batch)
    assert all(c.oa.score is None and c.interview.score is None for c in req.candidates)
    rows = [run.one_row(_fake_for(adapter.load_batch("b3")), batch, "k9", s, r) for s in ("default", "custom") for r in range(2)]
    assert all("ranking" in r for r in rows), [r for r in rows if "error" in r][:1]
    assert all("interview_missing" in x["flags"] and "oa_missing" in x["flags"] for r in rows for x in r["ranking"])
    text = report.build(rows, str(tmp_path))
    assert "service, default" in text and "CV length" in text and "interview score only" not in text
