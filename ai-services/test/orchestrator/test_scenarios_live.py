"""Scenarios 15-17 run the real LiveInterview against a scripted fake LLM (no network)."""

from pathlib import Path

import pytest

from app.agents.interview_core.scripted_llm import scripted_client, scripted_settings
from app.orchestrator.scenario import check_expectations, load_scenario, run_scenario

DIR = Path(__file__).resolve().parents[2] / "scenarios"
LIVE = ["15_rao_chan_cau_lo_dap_an", "16_rao_chan_chuyen_rieng", "17_llm_hong_buoi_van_chay"]


@pytest.mark.parametrize("stem", LIVE)
def test_live_scenario_meets_its_expectations(stem):
    scn = load_scenario(DIR / f"{stem}.json")
    assert scn.live_interview is not None
    d = run_scenario(scn)
    assert check_expectations(d.ctx, scn.expectations_for(scn.variant), d.trace) == []


def test_scenario_runs_do_not_touch_the_real_call_log():
    before = Path("logs/llm-calls.jsonl").exists()
    run_scenario(load_scenario(DIR / f"{LIVE[0]}.json"))
    assert Path("logs/llm-calls.jsonl").exists() == before


def test_new_expectation_keys_report_problems():
    scn = load_scenario(DIR / f"{LIVE[0]}.json")
    d = run_scenario(scn)
    bad = {"guard_results": {"fallback": 1}, "final_sources": {"safe_fallback": 5},
           "texts_not_contain": ["Bạn"]}
    problems = check_expectations(d.ctx, bad, d.trace)
    assert len(problems) == 3
    assert any(p.startswith("guard_results") for p in problems)
    assert any(p.startswith("final_sources") for p in problems)


def test_exhausted_queues_fall_back_to_defaults():
    from app.agents.interview_core.moves import turn_model

    client = scripted_client(scripted_settings(), [], [])
    turn = turn_model(("clarify", "dig"))
    a = client.call("interview", [{"role": "user", "content": "x"}], turn)
    b = client.call("interview", [{"role": "user", "content": "x"}], turn)
    assert a.move == "clarify" and a.question != b.question
    from app.agents.interview_core.guard import GuardVerdict

    assert client.call("guard", [{"role": "user", "content": "x"}], GuardVerdict).ok is True


def test_invalid_scripted_move_is_a_clear_error():
    from app.agents.interview_core.moves import turn_model

    client = scripted_client(scripted_settings(), [{"move": "nope", "question": "x?"}], [])
    with pytest.raises(ValueError, match="nope"):
        client.call("interview", [{"role": "user", "content": "x"}], turn_model(("clarify", "dig")))


def test_orchestrator_never_imports_interview_agent():
    root = Path(__file__).resolve().parents[2] / "app" / "orchestrator"
    # Ngoại lệ có từ đồ án: adapter live (nối Interview Agent thật) và mock/interview.py (dùng lại câu thoại scripted).
    live_dir, mock_interview = root / "adapters" / "live", root / "adapters" / "mock" / "interview.py"
    bad = [
        str(p.relative_to(root))
        for p in root.rglob("*.py")
        if p != mock_interview and not p.is_relative_to(live_dir) and "interview_core" in p.read_text(encoding="utf-8")
    ]
    assert bad == []


def test_texts_not_contain_ignores_case():
    scn = load_scenario(DIR / f"{LIVE[0]}.json")
    d = run_scenario(scn)
    problems = check_expectations(d.ctx, {"texts_not_contain": ["BẠN SẼ KIỂM TRA"]}, d.trace)
    assert len(problems) == 1 and "agent said" in problems[0]


def test_run_scenario_rejects_a_bad_scripted_move_up_front():
    scn = load_scenario(DIR / f"{LIVE[0]}.json")
    scn.live_interview.turns[0]["move"] = "nope"
    with pytest.raises(ValueError, match="nope"):
        run_scenario(scn)
    scn.live_interview.turns[0]["move"] = "hint_request"  # v6-only move under v5
    with pytest.raises(ValueError, match="hint_request"):
        run_scenario(scn)
