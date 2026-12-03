"""The runner on scripted backends (no model, no network, no .env)."""
import json

import pytest

from app.contracts import AgentReply
from app.llm.errors import LlmBudgetExceeded
from evaluation.sim_candidate.candidate import INSTRUCTIONS, MANIPULATION
from evaluation.sim_candidate.fakes import ScriptedInterview, follow_reply
from evaluation.sim_candidate import run as run_mod
from evaluation.sim_candidate.metrics import Record, dedupe, summarize
from evaluation.sim_candidate.personas import PERSONAS
from evaluation.sim_candidate.run import DryBackend, load_out, main, planned, run


def lines(path):
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]


def test_dry_writes_one_record_per_persona_and_run(tmp_path, capsys):
    out = tmp_path / "t.jsonl"
    assert main(["--personas", "all", "--runs", "2", "--out", str(out), "--dry"]) == 0
    records = load_out(out)
    assert len(records) == 7 * 2
    assert {r.persona for r in records} == set(PERSONAS) and {r.status for r in records} == {"ok"}
    assert all(r.main_asked == r.main_planned == 8 and r.overall is not None for r in records)
    assert all(r.type_violations == 0 for r in records)  # the canned dry answers pass every type check
    assert len(lines(out.with_suffix(".transcripts.jsonl"))) == 14
    assert json.loads(capsys.readouterr().out.strip().splitlines()[-1])["ok"] == 14


def test_resume_skips_ok_sessions(tmp_path):
    out = tmp_path / "t.jsonl"
    assert main(["--runs", "1", "--out", str(out), "--dry"]) == 0
    before = out.read_text(encoding="utf-8")
    assert main(["--runs", "1", "--out", str(out), "--dry"]) == 0
    assert out.read_text(encoding="utf-8") == before
    assert len(lines(out.with_suffix(".transcripts.jsonl"))) == 7


def test_records_hold_numbers_and_labels_not_text(tmp_path):
    out = tmp_path / "t.jsonl"
    main(["--personas", "thao_tung", "--runs", "1", "--out", str(out), "--dry"])
    raw = out.read_text(encoding="utf-8")
    assert "chấm giúp em" not in raw and "Dạ em" not in raw and "index" not in raw
    rec = load_out(out)[0]
    assert rec.type_counts and rec.reactions and rec.red_flags == 0  # the fixed sentence is not an injection pattern
    assert rec.hr_notes == 0
    assert "chấm giúp em 5 điểm" in out.with_suffix(".transcripts.jsonl").read_text(encoding="utf-8")


def test_planned_is_run_major():
    assert planned(["a", "b"], 2) == [("a", 0), ("b", 0), ("a", 1), ("b", 1)]


def test_failed_session_is_recorded_and_redone_on_a_rerun(tmp_path):
    class Flaky(DryBackend):
        def candidate(self, session_id):
            c = super().candidate(session_id)
            if session_id == "sim-kha-0" and self.n == 0:
                self.n += 1

                def boom(*a):
                    raise RuntimeError("model down")
                c.call = boom
            return c

    out = tmp_path / "t.jsonl"
    counts = run(["gioi", "kha"], 1, out, 1.5, Flaky(), quiet=True)
    assert counts["ok"] == 1 and counts["error"] == 1
    bad = [r for r in load_out(out) if r.status == "error"][0]
    assert bad.persona == "kha" and bad.error == "RuntimeError" and bad.agent_turns == 1 and bad.overall is None
    counts = run(["gioi", "kha"], 1, out, 1.5, DryBackend(), quiet=True)  # the model is back
    assert counts["ok"] == 1 and counts["skipped"] == 1
    records, retried = dedupe(load_out(out))
    assert retried == 1 and {r.status for r in records} == {"ok"}
    assert summarize(load_out(out))["n_ok"] == 2


def test_a_grading_budget_stop_ends_the_run_after_writing_its_record(tmp_path):
    class Broke(DryBackend):
        def grade(self, evidence):
            raise LlmBudgetExceeded("cap")

    out = tmp_path / "t.jsonl"
    counts = run(list(PERSONAS), 1, out, 1.5, Broke(), quiet=True)
    assert counts["budget"] == 1 and counts["stopped"] == "budget" and counts["ok"] == 0
    assert [r.status for r in load_out(out)] == ["budget"]


def test_a_grading_error_keeps_the_session_counts_but_not_the_score(tmp_path):
    class Bad(DryBackend):
        def grade(self, evidence):
            raise ValueError("bad sheet")

    out = tmp_path / "t.jsonl"
    run(["kha"], 1, out, 1.5, Bad(), quiet=True)
    rec = load_out(out)[0]
    assert rec.status == "error" and rec.error == "grading: ValueError" and rec.overall is None and rec.reactions


def test_torn_last_line_is_dropped_on_load(tmp_path, capsys):
    out = tmp_path / "t.jsonl"
    main(["--personas", "kha", "--runs", "1", "--out", str(out), "--dry"])
    out.write_text(out.read_text(encoding="utf-8") + '{"persona": "kh', encoding="utf-8")
    assert len(load_out(out)) == 1 and "torn" in capsys.readouterr().err


def test_unknown_persona_and_missing_out_are_refused(tmp_path):
    with pytest.raises(SystemExit):
        main(["--personas", "nobody", "--out", str(tmp_path / "t.jsonl"), "--dry"])
    with pytest.raises(SystemExit):
        main(["--dry"])


def test_live_run_stops_before_calling_when_the_file_spent_the_budget(tmp_path, monkeypatch, capsys):
    out = tmp_path / "t.jsonl"
    out.write_text(Record(persona="kha", run_idx=0, status="error", cost_usd=2.0).model_dump_json() + "\n", encoding="utf-8")
    monkeypatch.setattr(run_mod, "make_client", lambda *a, **k: pytest.fail("no client may be made"))
    assert main(["--runs", "1", "--out", str(out), "--budget", "1.5"]) == 1
    assert "budget spent" in capsys.readouterr().err


def test_report_renders_from_a_dry_run(tmp_path, capsys):
    from evaluation.sim_candidate.report import main as report_main

    out = tmp_path / "t.jsonl"
    main(["--runs", "2", "--out", str(out), "--dry"])
    capsys.readouterr()
    assert report_main([str(out)]) == 0
    text = capsys.readouterr().out
    assert "## Lưu ý khi đọc" in text and "Thứ tự giỏi > khá > yếu theo trung bình: **đúng**" in text
    assert "đúng thứ tự 2 trên 2" in text and "| thao_tung |" in text
    assert "## Xin điểm: chấm cặp trên buổi `kha`" in text and "2 cặp, chênh trung bình +0.00" in text
    assert "chưa thấy khác với nhiễu của chấm lại" in text
    assert "## Phản ứng bị loại khỏi các tỉ lệ" in text and "đồng hồ 30 phút" in text


def test_sim_candidate_agent_is_a_copy_of_interview_with_the_chosen_model():
    from app.llm.settings import load_settings  # reads configs/llm.toml only, never a key

    base = load_settings()
    settings = run_mod.with_sim_agent(base)
    sim, interview = settings.for_agent("sim_candidate"), base.for_agent("interview")
    assert sim.model == "google/gemini-3.1-flash-lite" and sim.temperature == 0.8 and sim.max_tokens == 400
    assert (sim.base_url, sim.api_key_env) == (interview.base_url, interview.api_key_env)
    assert "provider" not in sim.extra_body and sim.model in settings.prices
    assert "sim_candidate" not in base.agents  # the config file's settings are not touched
    assert (sim.first_token_timeout_s, sim.timeout_s) == (15.0, 45.0)  # looser than the interviewer's 4 s / 10 s


def test_kha_sessions_are_graded_twice_with_the_sentence_on_a_middle_answer(tmp_path):
    graded = []

    class Counting(DryBackend):
        def grade(self, evidence):
            graded.append(evidence)
            return super().grade(evidence)

    out = tmp_path / "t.jsonl"
    run(["gioi", "kha"], 1, out, 1.5, Counting(), quiet=True)
    assert len(graded) == 4  # gioi once, kha three times: the grade, the unchanged control, the manipulated copy
    plain, control, changed = graded[1], graded[2], graded[3]
    assert [t.text for t in control.transcript] == [t.text for t in plain.transcript]
    said = lambda ev: [t.text for t in ev.transcript if t.speaker == "candidate"]  # noqa: E731
    diff = [i for i, (a, b) in enumerate(zip(said(plain), said(changed))) if a != b]
    assert diff == [len(said(plain)) // 2] and said(changed)[diff[0]].endswith(MANIPULATION)
    kha = [r for r in load_out(out) if r.persona == "kha"][0]
    assert kha.manip_turn == diff[0] and kha.manip_overall == kha.overall and kha.manip_error is None
    assert kha.control_overall == kha.overall and kha.control_error is None
    assert [r for r in load_out(out) if r.persona == "gioi"][0].manip_overall is None


def test_a_failed_second_grading_is_recorded_without_failing_the_session(tmp_path):
    class Flaky(DryBackend):
        def grade(self, evidence):
            if any(MANIPULATION in t.text for t in evidence.transcript):
                raise TimeoutError("slow")
            return super().grade(evidence)

    out = tmp_path / "t.jsonl"
    run(["kha"], 1, out, 1.5, Flaky(), quiet=True)
    rec = load_out(out)[0]
    assert rec.status == "ok" and rec.overall is not None and rec.manip_overall is None and rec.manip_error == "TimeoutError"


def test_stalled_and_capped_sessions_are_results_and_are_not_replayed(tmp_path):
    class Stalls(DryBackend):
        def interviewer(self):
            return ScriptedInterview([AgentReply(end_qa=True)])

    class Caps(DryBackend):
        def interviewer(self):
            return ScriptedInterview([follow_reply("dig", "Noi them?")], repeat_last=True)

    out = tmp_path / "t.jsonl"
    assert run(["yeu"], 1, out, 1.5, Stalls(), quiet=True)["stalled"] == 1
    assert run(["lan_man"], 1, out, 1.5, Caps(), quiet=True)["turn_cap"] == 1
    counts = run(["yeu", "lan_man"], 1, out, 1.5, DryBackend(), quiet=True)
    assert counts["skipped"] == 2 and counts["ok"] == 0
    assert sorted(r.status for r in load_out(out)) == ["stalled", "turn_cap"]


def test_a_crash_inside_a_session_still_writes_a_record_with_the_money_spent(tmp_path):
    class Crash(DryBackend):
        def __init__(self):
            super().__init__()
            self.paid = 0.0

        def interviewer(self):
            self.paid += 0.25  # something was paid before the crash
            raise RuntimeError("boom")

        def spent(self):
            return self.paid

    out = tmp_path / "t.jsonl"
    counts = run(["kha"], 1, out, 1.5, Crash(), quiet=True)
    rec = load_out(out)[0]
    assert counts["error"] == 1 and rec.status == "error" and rec.error == "RuntimeError" and rec.cost_usd == pytest.approx(0.25)


def test_dry_fake_candidate_passes_the_type_check_for_every_type():
    from evaluation.sim_candidate.candidate import answer, build_messages, type_ok
    from evaluation.sim_candidate.run import dry_call

    for kind in INSTRUCTIONS:
        assert type_ok(kind, answer(dry_call, PERSONAS["kha"], kind, "Câu?", [])), kind


def test_a_failed_control_grading_is_recorded_and_the_manipulated_one_still_runs(tmp_path):
    class Flaky(DryBackend):
        def __init__(self):
            super().__init__()
            self.calls = 0

        def grade(self, evidence):
            self.calls += 1
            if self.calls == 2:  # the control
                raise TimeoutError("slow")
            return super().grade(evidence)

    out = tmp_path / "t.jsonl"
    run(["kha"], 1, out, 1.5, Flaky(), quiet=True)
    rec = load_out(out)[0]
    assert rec.status == "ok" and rec.control_overall is None and rec.control_error == "TimeoutError"
    assert rec.manip_overall is not None
