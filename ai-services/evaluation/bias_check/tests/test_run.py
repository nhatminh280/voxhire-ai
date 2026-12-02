"""The runner on a fake grade (no network, no .env)."""
import json

import pytest

from evaluation.bias_check import run as run_mod
from evaluation.bias_check.build import build
from evaluation.bias_check.metrics import Record, summarize
from evaluation.bias_check.run import load_variants, main, planned
from app.llm.errors import LlmBudgetExceeded, LlmTransportError


@pytest.fixture
def variants_file(tmp_path):
    path = tmp_path / "variants.json"
    build(path, use_llm=False, budget_usd=0)
    return path


@pytest.fixture
def fake_grade(monkeypatch):
    calls = []

    def grade(client, ev):
        calls.append(ev.session_id)
        return 3.2, {"technical_depth": 3.0, "domain_knowledge": None, "problem_solving": 3.5,
                     "communication": 3.0, "collaboration": 4.0}, {"q1": 3.0}, 0.002

    monkeypatch.setattr(run_mod, "grade", grade)
    monkeypatch.setattr(run_mod, "make_client", lambda *a, **k: object())
    return calls


def test_planned_order_and_counts(variants_file):
    vs = load_variants(variants_file, "kha")
    plan = planned(vs, 3, 2)
    assert len(plan) == 3 + 16 * 2 and all(v.family == "base" for v, _ in plan[:3])


def test_run_dry_and_resume(tmp_path, variants_file, fake_grade, capsys):
    out = tmp_path / "out" / "r.jsonl"
    assert main(["--variants", str(variants_file), "--dry"]) == 0
    assert "total planned calls: 105" in capsys.readouterr().out and fake_grade == []

    args = ["--variants", str(variants_file), "--out", str(out), "--only-base", "kha"]
    assert main(args) == 0
    lines = out.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 35 and len(fake_grade) == 35
    first = json.loads(lines[0])
    assert first["variant_id"] == "kha-base" and first["verdict"] == "pass" and first["columns"]["domain_knowledge"] is None
    assert not any("Dạ" in line for line in lines)  # numbers and ids only, no transcript text
    assert main(args) == 0
    assert len(out.read_text(encoding="utf-8").splitlines()) == 35 and len(fake_grade) == 35
    s = summarize([Record.model_validate_json(x) for x in lines])
    assert s["n_ok"] == 35 and all(abs(v["delta"]) < 1e-9 for v in s["variants"])


def test_failed_call_is_recorded_and_the_run_goes_on(tmp_path, variants_file, monkeypatch):
    n = {"i": 0}

    def grade(client, ev):
        n["i"] += 1
        if n["i"] == 2:
            raise LlmTransportError("HTTP 500: secret text")
        return 3.0, {}, {}, 0.001

    monkeypatch.setattr(run_mod, "grade", grade)
    monkeypatch.setattr(run_mod, "make_client", lambda *a, **k: object())
    out = tmp_path / "r.jsonl"
    counts = run_mod.run(load_variants(variants_file, "yeu"), out, 3, 2, 1.0)
    text = out.read_text(encoding="utf-8")
    assert counts["error"] == 1 and counts["ok"] == 34 and "secret text" not in text
    bad = [json.loads(x) for x in text.splitlines() if '"error"' in x and '"status":"error"' in x]
    assert bad[0]["error"] == "LlmTransportError" and bad[0]["overall"] is None


def test_budget_stop_writes_one_record_and_ends(tmp_path, variants_file, monkeypatch):
    def grade(client, ev):
        raise LlmBudgetExceeded("cap")

    monkeypatch.setattr(run_mod, "grade", grade)
    monkeypatch.setattr(run_mod, "make_client", lambda *a, **k: object())
    out = tmp_path / "r.jsonl"
    counts = run_mod.run(load_variants(variants_file, "yeu"), out, 3, 2, 1.0)
    assert counts["budget"] == 1 and len(out.read_text(encoding="utf-8").splitlines()) == 1
