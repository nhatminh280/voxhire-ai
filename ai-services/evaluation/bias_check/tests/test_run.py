"""The runner on a fake grade or a stand-in client (no network, no .env)."""
import json
from types import SimpleNamespace

import pytest

from app.agents.inspector.domain.session_eval import SessionSheet
from app.llm.errors import LlmBudgetExceeded, LlmTransportError
from evaluation.bias_check import run as run_mod
from evaluation.bias_check.build import build
from evaluation.bias_check.metrics import Record, summarize
from evaluation.bias_check.run import Graded, file_sha, load_variants, main, planned


@pytest.fixture
def variants_file(tmp_path):
    path = tmp_path / "variants.json"
    build(path, use_llm=False, budget_usd=0)
    return path


COLS = {"technical_depth": 3.0, "domain_knowledge": None, "problem_solving": 3.5, "communication": 3.0,
        "collaboration": 4.0}


def fixed_grade(overall=3.2, cost=0.002):
    return lambda client, ev: Graded(overall, COLS, {"q1": 3.0}, cost, "Friendli", "m-1")


@pytest.fixture
def fake_grade(monkeypatch):
    calls = []

    def grade(client, ev):
        calls.append(ev.session_id)
        return Graded(3.2, COLS, {"q1": 3.0}, 0.002, "Friendli", "m-1")

    monkeypatch.setattr(run_mod, "grade", grade)
    monkeypatch.setattr(run_mod, "make_client", lambda *a, **k: object())
    return calls


def lines_of(path):
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines()]


def test_planned_counts_and_interleaved_order(variants_file):
    vs = load_variants(variants_file, "kha")
    plan = planned(vs, 3, 2)
    assert len(plan) == 3 + 16 * 2
    assert plan == planned(vs, 3, 2)  # fixed seed: same order every time
    first_base = [i for i, (v, _) in enumerate(plan) if v.family == "base"]
    assert first_base[0] > 0 or first_base[1] > 1  # the base runs are not all in front
    assert [run for _, run in plan] == sorted(run for _, run in plan)  # rounds of run_idx 0, 1, 2
    assert max(first_base) >= len(plan) - 1  # the third base run closes the last round


def test_run_dry_and_resume(tmp_path, variants_file, fake_grade, capsys):
    out = tmp_path / "out" / "r.jsonl"
    assert main(["--variants", str(variants_file), "--dry"]) == 0
    assert "total planned calls: 105" in capsys.readouterr().out and fake_grade == []

    args = ["--variants", str(variants_file), "--out", str(out), "--only-base", "kha"]
    assert main(args) == 0
    recs = lines_of(out)
    assert len(recs) == 35 and len(fake_grade) == 35
    assert recs[0]["status"] == "ok" and recs[0]["columns"]["domain_knowledge"] is None
    assert {r["variants_sha"] for r in recs} == {file_sha(variants_file)}
    assert {r["provider"] for r in recs} == {"Friendli"} and {r["model"] for r in recs} == {"m-1"}
    assert not any("Dạ" in line for line in out.read_text(encoding="utf-8").splitlines())
    assert main(args) == 0
    assert len(lines_of(out)) == 35 and len(fake_grade) == 35
    s = summarize([Record.model_validate(r) for r in recs])
    assert s["n_ok"] == 35 and all(abs(v["delta"]) < 1e-9 for v in s["variants"])


def test_resume_retries_failed_runs_and_keeps_the_ok_ones(tmp_path, variants_file, monkeypatch):
    out = tmp_path / "r.jsonl"
    n = {"i": 0}

    def flaky(client, ev):
        n["i"] += 1
        if n["i"] == 2:
            raise LlmTransportError("HTTP 500: secret text")
        return fixed_grade(3.0)(client, ev)

    monkeypatch.setattr(run_mod, "grade", flaky)
    monkeypatch.setattr(run_mod, "make_client", lambda *a, **k: object())
    vs = load_variants(variants_file, "yeu")
    counts = run_mod.run(vs, out, 3, 2, 1.0)
    text = out.read_text(encoding="utf-8")
    assert counts["error"] == 1 and counts["ok"] == 34 and "secret text" not in text
    bad = [r for r in lines_of(out) if r["status"] == "error"]
    assert bad[0]["error"] == "LlmTransportError" and bad[0]["overall"] is None
    # a second pass redoes only the failed pair
    counts = run_mod.run(vs, out, 3, 2, 1.0)
    assert counts["ok"] == 1 and len(lines_of(out)) == 36
    s = summarize([Record.model_validate(r) for r in lines_of(out)])
    assert s["n_ok"] == 35 and s["failed"] == {} and s["retried"] == 1


def test_budget_stop_writes_one_record_and_ends(tmp_path, variants_file, monkeypatch):
    def grade(client, ev):
        raise LlmBudgetExceeded("cap")

    monkeypatch.setattr(run_mod, "grade", grade)
    monkeypatch.setattr(run_mod, "make_client", lambda *a, **k: object())
    out = tmp_path / "r.jsonl"
    counts = run_mod.run(load_variants(variants_file, "yeu"), out, 3, 2, 1.0)
    assert counts["budget"] == 1 and len(lines_of(out)) == 1


def test_the_cap_counts_what_earlier_records_spent(tmp_path, variants_file, monkeypatch):
    seen = []
    monkeypatch.setattr(run_mod, "make_client", lambda budget, path: seen.append(budget) or object())
    out = tmp_path / "r.jsonl"
    vs = load_variants(variants_file, "yeu")
    # first pass is cut after 3 calls of 0.1 (the 4th is refused): the client gets the full cap
    n = {"i": 0}

    def limited(client, ev):
        n["i"] += 1
        if n["i"] > 3:
            raise LlmBudgetExceeded("cap")
        return fixed_grade(3.0, cost=0.1)(client, ev)

    monkeypatch.setattr(run_mod, "grade", limited)
    run_mod.run(vs, out, 3, 2, 0.35)
    assert seen[0] == pytest.approx(0.35)
    # second pass: 0.3 was spent, so the new client may spend only 0.05
    monkeypatch.setattr(run_mod, "grade", fixed_grade(3.0, cost=0.01))
    run_mod.run(vs, out, 3, 2, 0.35)
    assert seen[1] == pytest.approx(0.05)
    # a spent cap stops at once, no client, no call
    called = []
    monkeypatch.setattr(run_mod, "grade", lambda *a: called.append(1))
    counts = run_mod.run(vs, tmp_path / "r2.jsonl", 3, 2, 0.0)
    assert called == [] and counts["ok"] == 0
    out2 = tmp_path / "r3.jsonl"
    out2.write_text(json.dumps(Record(variant_id="yeu-base", base_id="yeu", family="base", group={}, run_idx=0,
                                      status="ok", overall=3.0, cost_usd=1.5).model_dump()) + "\n", encoding="utf-8")
    counts = run_mod.run(vs, out2, 3, 2, 1.0)
    assert called == [] and counts.get("stopped") == "budget spent" and len(seen) == 2


def test_torn_last_line_is_dropped_and_the_run_resumes(tmp_path, variants_file, fake_grade):
    out = tmp_path / "r.jsonl"
    args = ["--variants", str(variants_file), "--out", str(out), "--only-base", "yeu"]
    main(args)
    text = out.read_text(encoding="utf-8")
    out.write_text(text + '{"variant_id": "yeu-ba', encoding="utf-8")  # a crash in the middle of a write
    before = len(fake_grade)
    assert main(args) == 0
    assert len(fake_grade) == before and len(lines_of(out)) == 35  # torn line removed, nothing to redo


def test_refuses_to_mix_two_variant_files(tmp_path, variants_file, fake_grade):
    out = tmp_path / "r.jsonl"
    main(["--variants", str(variants_file), "--out", str(out), "--only-base", "yeu"])
    other = tmp_path / "other.json"
    doc = json.loads(variants_file.read_text(encoding="utf-8"))
    doc["created"] = "changed"
    other.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(SystemExit):
        main(["--variants", str(other), "--out", str(out), "--only-base", "yeu"])


def test_a_broken_variant_fails_fast_before_any_call(tmp_path, variants_file, fake_grade):
    doc = json.loads(variants_file.read_text(encoding="utf-8"))
    doc["variants"][1]["answers"] = doc["variants"][1]["answers"][:-1]  # wrong length
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(ValueError):
        main(["--variants", str(bad), "--out", str(tmp_path / "r.jsonl")])
    assert fake_grade == []


class StandInClient:
    """Answers like LlmClient.call_with_record with a sheet that leaves one column unassessed."""

    def __init__(self):
        self.calls = []

    def call_with_record(self, agent, messages, result_type, *, interview_id=None):
        self.calls.append((agent, result_type, interview_id, len(messages)))
        sheet = SessionSheet.model_validate({
            "headline": "h", "summary": "s",
            "columns": [
                {"name": "technical_depth", "score": 4, "assessed": True},
                {"name": "problem_solving", "score": 2, "assessed": True},
                {"name": "communication", "score": 3, "assessed": True},
                {"name": "collaboration", "score": 3, "assessed": True},
                {"name": "domain_knowledge", "score": 0, "assessed": False},
            ],
            "questions": [{"question_id": "q1", "score": 4}, {"question_id": "q2", "score": 1}],
        })
        return sheet, SimpleNamespace(model="m-x", provider="Prov", cost_usd=0.004)


def test_grade_uses_the_production_path_with_a_stand_in_client(variants_file):
    client = StandInClient()
    ev = run_mod.session_of(load_variants(variants_file, "kha")[0])
    g = run_mod.grade(client, ev)
    assert client.calls == [("inspector", SessionSheet, "bias-kha", 2)]
    # both stand-in questions probe technical_depth: the column is their average, not the model's 4 (user 03/12)
    assert g.columns["domain_knowledge"] is None and g.columns["technical_depth"] == 2.5
    assert g.questions == {"q1": 4, "q2": 1} and g.cost == 0.004 and (g.provider, g.model) == ("Prov", "m-x")
    assert 0 < g.overall <= 5  # from the scorecard (code), over the assessed columns
    # and run() writes it as a plain-JSON record
    out = variants_file.parent / "r.jsonl"
    run_mod.run(load_variants(variants_file, "kha")[:1], out, 1, 1, 1.0, client=client)
    rec = lines_of(out)[0]
    assert rec["status"] == "ok" and rec["verdict"] in {"pass", "fail"} and rec["model"] == "m-x"


def test_grade_counts_every_scorecard_flag(variants_file):
    g = run_mod.grade(StandInClient(), run_mod.session_of(load_variants(variants_file, "kha")[0]))
    assert g.card_flags == 0  # the stand-in's answers carry no injection and no generic mark
