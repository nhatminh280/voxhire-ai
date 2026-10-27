"""JSONL logs hold every processed event and every question (§7)."""

import json
from pathlib import Path

from app.contracts import Variant
from app.orchestrator.logs import SessionLogger
from app.orchestrator.run import main
from app.orchestrator.scenario import load_scenario, run_scenario

SCEN = Path(__file__).resolve().parents[2] / "scenarios"


def test_logs_hold_every_event_and_every_question(tmp_path):
    logger = SessionLogger(tmp_path)
    d = run_scenario(load_scenario(SCEN / "13_so_sanh_v1_v2_v3.json"), variant=Variant.V2, logger=logger)
    sid = d.session.interview_id
    assert len(logger.session_path(sid).read_text(encoding="utf-8").splitlines()) == len(d.trace)
    lines = logger.questions_path(sid).read_text(encoding="utf-8").splitlines()
    questions = [json.loads(line) for line in lines]
    assert len(questions) == len(d.ctx.question_log)
    assert {"attempt", "variant", "phase", "turn_index", "trigger", "text", "source", "move", "guard"} <= set(questions[0])
    assert any(q["guard"] == "off" for q in questions)  # V2: live questions were not guarded


def test_a_rerun_replaces_the_old_logs(tmp_path):
    logger = SessionLogger(tmp_path)
    scn = load_scenario(SCEN / "04_khong_den.json")
    run_scenario(scn, logger=logger)
    d = run_scenario(scn, logger=logger)
    assert len(logger.session_path(d.session.interview_id).read_text(encoding="utf-8").splitlines()) == len(d.trace)


def test_cli_writes_logs(tmp_path):
    assert main([str(SCEN / "01_intern_binh_thuong.json"), "--quiet", "--log-dir", str(tmp_path)]) == 0
    assert (tmp_path / "01_intern_binh_thuong-V3.session.jsonl").exists()
    assert (tmp_path / "01_intern_binh_thuong-V3.questions.jsonl").exists()
