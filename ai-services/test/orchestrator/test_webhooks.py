"""build_webhooks: one FSM step (before / after ctx + trace) -> the Orchestrator -> BE webhooks (spec 5.3)."""

import json

import pytest

from app.contracts import (
    AgentFailed,
    CandidateJoined,
    CandidateLeft,
    CandidateRejoined,
    CandidateSpoke,
    EndReason,
    EndRequested,
    HrChoice,
    HrDecision,
    InterviewerJoined,
    InterviewerSpoke,
    PartSubmitted,
    PrecheckResult,
    Tick,
)
from app.orchestrator.background.webhooks import NOTICE_KINDS, build_webhooks, state_reason
from test.orchestrator.factories import RULES, S, T0, V2_T0, at_state, make_spec, oa_in_coding, run_event, v2_apply, v2_ctx

JOIN = CandidateJoined(ts=V2_T0)
PRECHECK = PrecheckResult(ts=V2_T0 + 60, passed=True, consent=True)
SID = "s-screening"
LEFT = V2_T0 + 100
HR = "hr:u1"


def _screening_in_qa():
    return v2_apply(v2_ctx(), JOIN, PRECHECK)


def _hooks(before, event, *, start_seq=4):
    after, trace = run_event(before, event)
    return after, build_webhooks(before, after, trace, start_seq=start_seq, ts=event.ts)


def _types(hooks):
    return [h["type"] for h in hooks]


def test_v1_context_makes_no_webhook():
    before = at_state(S.in_qa)
    assert before.spec is None
    after, trace = run_event(before, CandidateLeft(ts=T0 + 200))
    assert build_webhooks(before, after, trace, start_seq=0, ts=T0 + 200) == []


def test_candidate_left_makes_state_change_and_notice():
    before = _screening_in_qa()
    after, hooks = _hooks(before, CandidateLeft(ts=LEFT))
    assert after.state == S.disconnected
    assert _types(hooks) == ["session.state_changed", "session.notice"]  # progress is unchanged: no progress hook
    assert [h["seq"] for h in hooks] == [5, 6] and hooks[0]["event_id"] == f"{SID}:5"
    assert hooks[0]["data"]["reason"] == "candidate_left" and hooks[1]["data"]["kind"] == "disconnected"
    assert hooks[0]["data"]["from"] == "in_qa" and hooks[0]["data"]["to"] == "disconnected"
    assert "hr_decision" not in hooks[0]["data"] and "error_code" not in hooks[0]["data"]


def test_awaiting_hr_carries_hr_decision():
    before = v2_apply(_screening_in_qa(), CandidateLeft(ts=LEFT))
    after, hooks = _hooks(before, Tick(ts=LEFT + RULES.rejoin_window_s))
    assert after.state == S.awaiting_hr
    changed = hooks[0]["data"]
    assert changed["to"] == "awaiting_hr" and changed["reason"] == "candidate_left"
    assert changed["hr_decision"] == {"reason": "candidate_left", "since": after.awaiting_hr_since,
                                      "options": ["continue", "score_partial", "cancel"]}
    assert "error_code" not in changed
    assert "session.notice" not in _types(hooks)  # needs_decision is not a spec notice kind


def test_failed_carries_error_code_and_hr_decision():
    before = _screening_in_qa()
    after, hooks = _hooks(before, AgentFailed(ts=LEFT, agent="interview", error="boom"))
    assert after.state == S.failed
    data = hooks[0]["data"]
    assert data["reason"] == "agent_failed" and data["error_code"] == "agent_failed"
    assert data["hr_decision"]["options"] == ["rescore", "cancel"]
    assert "session.notice" not in _types(hooks)  # NotifyHr agent_failed is not a notice


def _step(event_type, was, to, **event):
    return {"event": {"type": event_type, **event}, "from": was, "to": to, "rejected": None, "effects": []}


def _after(**fields):
    return v2_ctx().model_copy(update=fields)


# (step, fields of the final ctx, reason): one row of the spec table (rows above win)
REASON_CASES = [
    (_step("tick", "scheduled", "awaiting_hr"), {"hr_reason": "no_show"}, "no_show"),
    (_step("worker_lost", "in_qa", "awaiting_hr"), {"hr_reason": "worker_lost"}, "worker_lost"),
    (_step("hr_decision", "awaiting_hr", "awaiting_hr", choice="cancel"), {"hr_reason": "x"}, "x"),  # awaiting_hr wins
    (_step("agent_failed", "in_qa", "failed"), {"end_reason": EndReason.agent_failed}, "agent_failed"),
    (_step("hr_decision", "awaiting_hr", "in_qa", choice="continue"), {}, "hr_continue"),
    (_step("hr_decision", "awaiting_hr", "evaluating", choice="score_partial"), {}, "hr_score_partial"),
    (_step("hr_decision", "awaiting_hr", "scheduled", choice="reschedule"), {}, "hr_reschedule"),
    (_step("hr_decision", "awaiting_hr", "canceled", choice="cancel"), {}, "hr_cancel"),
    (_step("hr_decision", "failed", "evaluating", choice="rescore"), {}, "hr_rescore"),
    (_step("end_requested", "in_qa", "evaluating"), {}, "end_requested"),
    (_step("tick", "in_qa", "evaluating"), {"end_reason": EndReason.time_cap}, "time_cap"),
    (_step("candidate_joined", "scheduled", "precheck"), {}, "candidate_joined"),
    (_step("tick", "scheduled", "precheck"), {}, "candidate_joined"),  # joined 10' early, the tick opens precheck
    (_step("precheck_result", "precheck", "in_qa"), {}, "precheck_passed"),
    (_step("candidate_left", "in_qa", "disconnected"), {}, "candidate_left"),
    (_step("candidate_rejoined", "disconnected", "in_qa"), {}, "rejoined"),
    (_step("evaluation_done", "evaluating", "awaiting_review"), {}, "evaluation_done"),
    (_step("tick", "in_qa", "evaluating"), {}, "time_up"),
    (_step("part_submitted", "in_quiz", "in_coding", part="quiz", problem_index=0), {}, "part_done"),
    (_step("agent_turn", "in_qa", "in_closing"), {}, "part_done"),
    (_step("candidate_spoke", "in_qa", "evaluating"), {}, "part_done"),
    (_step("section_switched", "in_qa", "in_coding"), {}, "part_done"),
]


@pytest.mark.parametrize("step,fields,reason", REASON_CASES)
def test_state_reason_table(step, fields, reason):
    assert state_reason(step, _after(**fields)) == reason


def test_state_reason_matches_hr_choice_values():
    step = _step("hr_decision", "awaiting_hr", "in_qa", choice=HrChoice.continue_.value)
    assert state_reason(step, _after()) == "hr_continue"


def test_real_hr_continue_and_cancel_reasons():
    before = v2_apply(_screening_in_qa(), CandidateLeft(ts=LEFT), Tick(ts=LEFT + RULES.rejoin_window_s))
    after, hooks = _hooks(before, HrDecision(ts=LEFT + 1000, choice=HrChoice.continue_, actor=HR))
    assert after.state == S.disconnected and hooks[0]["data"]["reason"] == "hr_continue"  # back to the left part, rejoin window open
    assert "hr_decision" not in hooks[0]["data"]
    after, hooks = _hooks(before, HrDecision(ts=LEFT + 1000, choice=HrChoice.cancel, actor=HR))
    assert after.state == S.canceled and hooks[0]["data"]["reason"] == "hr_cancel"
    assert "session.notice" not in _types(hooks)  # NotifyHr canceled is not a spec notice kind


def test_reschedule_makes_state_change_but_no_rescheduled_notice():
    before = v2_apply(v2_ctx(), Tick(ts=V2_T0 + 300))
    assert before.hr_reason == "no_show"
    event = HrDecision(ts=V2_T0 + 400, choice=HrChoice.reschedule, actor=HR, new_scheduled_at=V2_T0 + 86400)
    after, hooks = _hooks(before, event)
    assert after.state == S.scheduled
    assert hooks[0]["type"] == "session.state_changed" and hooks[0]["data"]["reason"] == "hr_reschedule"
    assert "session.notice" not in _types(hooks)


def test_reschedule_while_scheduled_makes_no_webhook():
    before = v2_ctx()
    event = HrDecision(ts=V2_T0 - 3600, choice=HrChoice.reschedule, actor=HR, new_scheduled_at=V2_T0 + 86400)
    after, trace = run_event(before, event)
    assert trace[0]["from"] == trace[0]["to"] == "scheduled"
    assert any(e["type"] == "notify_hr" and e["kind"] == "rescheduled" for e in trace[0]["effects"])
    assert build_webhooks(before, after, trace, start_seq=0, ts=event.ts) == []


def test_notice_kinds_are_the_spec_list_and_other_notify_hr_are_dropped():
    assert NOTICE_KINDS == {"late_join", "joined_early", "disconnected", "rejoined", "candidate_back",
                            "interviewer_joined", "interviewer_left", "worker_lost", "ai_degraded", "rescore_failed"}
    before = _screening_in_qa()
    trace = [{"event": {"type": "tick"}, "from": "in_qa", "to": "in_qa", "rejected": None, "effects": [
        {"type": "notify_hr", "kind": kind, "message": "m"}
        for kind in ("needs_decision", "canceled", "rescheduled", "scheduled", "report_ready", "episode",
                     "needs_review", "agent_failed", "ai_degraded")]}]
    hooks = build_webhooks(before, before, trace, start_seq=0, ts=1.0)
    assert [h["data"]["kind"] for h in hooks] == ["ai_degraded"]


def test_progress_hook_when_progress_changes():
    before = v2_ctx(make_spec("oa"))
    after, hooks = _hooks(before, JOIN)  # precheck: nothing opened yet, progress stays the same
    assert _types(hooks) == ["session.state_changed"]
    after, hooks = _hooks(after, PRECHECK)  # the quiz opens: phase and deadline change
    assert _types(hooks) == ["session.state_changed", "session.progress"]
    progress = hooks[1]["data"]
    assert progress["timer_warning"] is None and progress["progress"]["phase"] == "quiz"
    assert hooks[0]["data"]["progress"] == progress["progress"]


def test_next_problem_changes_progress_without_a_state_change():
    before = oa_in_coding()
    assert before.state == S.in_coding and before.problem_index == 0
    after, hooks = _hooks(before, Tick(ts=before.deadline))
    assert after.state == S.in_coding and after.problem_index == 1
    assert _types(hooks) == ["session.progress", "session.part_closed"]  # the closed problem is told after progress
    assert hooks[0]["data"]["progress"]["parts"][0]["index"] == 2


def test_timer_warning_becomes_progress_with_2m_left():
    before = _screening_in_qa()
    ts = before.deadline - RULES.warn_before_s + 1
    after, hooks = _hooks(before, Tick(ts=ts))
    assert after.state == S.in_qa
    assert _types(hooks) == ["session.progress"]
    assert hooks[0]["data"]["timer_warning"] == "2m_left"
    assert hooks[0]["data"]["progress"]["deadline"] == before.deadline


def test_state_changed_notice_warning_then_progress_order():
    before = _screening_in_qa()
    trace = [
        {"event": {"type": "tick"}, "from": "in_qa", "to": "disconnected", "rejected": None, "effects": [
            {"type": "timer_warning", "phase": "qa", "remaining_s": 100.0},
            {"type": "hr_reminder", "since": 5.0, "hours": 24},
            {"type": "notify_hr", "kind": "disconnected", "message": "m"}]}]
    hooks = build_webhooks(before, before, trace, start_seq=0, ts=1.0)
    assert _types(hooks) == ["session.state_changed", "session.notice", "session.hr_reminder", "session.progress"]
    assert [h["seq"] for h in hooks] == [1, 2, 3, 4]


def _quan_sat_in_qa():
    return v2_apply(v2_ctx(make_spec("screening", "quan_sat", duration_minutes=40)), JOIN, PRECHECK)


@pytest.mark.parametrize("kind, offset", [("duration_reached", 15 * 60), ("cap_in_5m", 5 * 60)])
def test_observe_warning_becomes_progress_timer_warning(kind, offset):
    before = _quan_sat_in_qa()
    if kind == "cap_in_5m":
        before = run_event(before, Tick(ts=before.deadline - 15 * 60))[0]
    after, hooks = _hooks(before, Tick(ts=before.deadline - offset))
    assert after.state == S.in_qa
    assert _types(hooks) == ["session.progress"]
    assert hooks[0]["data"]["timer_warning"] == kind
    assert hooks[0]["data"]["progress"]["deadline"] == before.deadline  # a warning moves nothing
    assert hooks[0]["seq"] == 5


def test_late_tick_sends_both_observe_warnings_in_order():
    before = _quan_sat_in_qa()
    after, hooks = _hooks(before, Tick(ts=before.deadline - 100))
    assert _types(hooks) == ["session.progress", "session.progress"]
    assert [h["data"]["timer_warning"] for h in hooks] == ["duration_reached", "cap_in_5m"]
    assert [h["seq"] for h in hooks] == [5, 6]


def test_a_warning_suppresses_the_plain_progress_hook():
    """When a step has a warning, its ``session.progress`` carries it; no second, plain one for the same change."""
    before = _screening_in_qa()
    after = before.model_copy(update={"deadline": before.deadline + 60})  # progress_v2(after) differs
    trace = [{"event": {"type": "tick"}, "from": "in_qa", "to": "in_qa", "rejected": None,
              "effects": [{"type": "timer_warning", "kind": "cap_in_5m", "phase": "qa", "remaining_s": 300.0}]}]
    hooks = build_webhooks(before, after, trace, start_seq=0, ts=1.0)
    assert [(h["type"], h["data"]["timer_warning"]) for h in hooks] == [("session.progress", "cap_in_5m")]


def test_needs_decision_notify_is_not_a_notice():
    before = v2_ctx()
    after, hooks = _hooks(before, Tick(ts=V2_T0 + 300))
    assert after.state == S.awaiting_hr
    assert hooks[0]["type"] == "session.state_changed" and hooks[0]["data"]["reason"] == "no_show"
    assert "session.notice" not in _types(hooks)


def test_interviewer_joined_in_quan_sat_is_a_notice_webhook():
    before = v2_apply(v2_ctx(make_spec("screening", "quan_sat")), JOIN, PRECHECK)
    ev = InterviewerJoined(ts=V2_T0 + 70, participant_id="iv-s-1-1", name="Tran Thi Bich")
    after, hooks = _hooks(before, ev)
    assert after.state == before.state and _types(hooks) == ["session.notice"]
    assert hooks[0]["data"] == {"kind": "interviewer_joined", "message": "Người phỏng vấn đã vào phòng"}
    assert "Tran" not in json.dumps(hooks) and "iv-s-1-1" not in json.dumps(hooks)


def test_interviewer_speech_makes_no_webhook():
    before = v2_apply(v2_ctx(make_spec("screening", "quan_sat")), JOIN, PRECHECK)
    after, hooks = _hooks(before, InterviewerSpoke(ts=V2_T0 + 80, participant_id="iv-s-1-1", name="B", text="lời của người hỏi"))
    assert after.transcript.turns[-1].role == "interviewer" and hooks == []


def test_hr_reminder_webhook():
    before = v2_apply(v2_ctx(), Tick(ts=V2_T0 + 300))
    after, hooks = _hooks(before, Tick(ts=V2_T0 + 300 + 24 * 3600))
    assert _types(hooks) == ["session.hr_reminder"]
    assert hooks[0]["data"] == {"since": V2_T0 + 300, "hours": 24}


def test_body_shape():
    before = _screening_in_qa()
    after, hooks = _hooks(before, CandidateLeft(ts=LEFT), start_seq=9)
    for h in hooks:
        assert set(h) == {"event_id", "seq", "type", "session_id", "application_id", "ts", "data"}
        assert h["session_id"] == SID and h["application_id"] == "app-1" and h["ts"] == LEFT
        assert h["event_id"] == f"{SID}:{h['seq']}"
    assert [h["seq"] for h in hooks] == [10, 11]


def _all_hooks(ctx, events):
    hooks = []
    for event in events:
        after, trace = run_event(ctx, event)
        hooks += build_webhooks(ctx, after, trace, start_seq=len(hooks), ts=event.ts)
        ctx = after
    return ctx, hooks


def test_no_webhook_carries_candidate_text_or_quiz_answer():
    oa = v2_ctx(make_spec("oa"))
    quiz_ctx_events = [JOIN, PRECHECK, PartSubmitted(ts=V2_T0 + 70, part="quiz", problem_index=0)]
    oa, hooks = _all_hooks(oa, quiz_ctx_events)
    oa, more = _all_hooks(oa, [Tick(ts=oa.deadline), Tick(ts=oa.deadline + 20 * 60 + 5)])
    hooks += more
    ai = v2_ctx(make_spec("screening", "ai"))
    ai, more = _all_hooks(ai, [JOIN, PRECHECK, CandidateSpoke(ts=V2_T0 + 90, text="CHU-UNG-VIEN toi lam backend"),
                              CandidateLeft(ts=V2_T0 + 120)])
    hooks += more
    assert len(hooks) >= 5
    blob = json.dumps(hooks)
    assert "CHU-UNG-VIEN" not in blob and '"answer"' not in blob and "cv_text" not in blob


def test_part_closed_webhook_has_bank_ids_and_reason():
    before = v2_apply(v2_ctx(make_spec("oa")), JOIN, PRECHECK)
    after, hooks = _hooks(before, PartSubmitted(ts=V2_T0 + 70, part="quiz"), start_seq=0)
    assert _types(hooks) == ["session.state_changed", "session.progress", "session.part_closed"]
    assert hooks[2]["data"] == {"part": "quiz", "problem_index": None, "problem_id": None, "version": None,
                                "reason": "submitted", "closed_at": V2_T0 + 70}
    assert [h["seq"] for h in hooks] == [1, 2, 3]
    problem_deadline = after.deadline
    after, hooks = _hooks(after, Tick(ts=problem_deadline), start_seq=3)  # problem 0 times out, problem 1 opens
    assert _types(hooks) == ["session.progress", "session.part_closed"]
    assert hooks[1]["data"] == {"part": "coding", "problem_index": 0, "problem_id": "p1", "version": 1,
                                "reason": "time_up", "closed_at": problem_deadline}
    after, hooks = _hooks(after, PartSubmitted(ts=after.deadline - 5, part="coding", problem_index=1), start_seq=5)
    assert _types(hooks) == ["session.state_changed", "session.progress", "session.part_closed"]
    assert hooks[2]["data"]["problem_id"] == "p2" and hooks[2]["data"]["reason"] == "submitted"


def test_part_closed_webhook_is_one_per_new_closed_part_and_has_no_answers():
    before = v2_apply(v2_ctx(make_spec("oa")), JOIN, PRECHECK)
    after, trace = run_event(before, PartSubmitted(ts=V2_T0 + 70, part="quiz"))
    assert len(build_webhooks(before, after, trace, start_seq=0, ts=1.0)) == 3
    again = build_webhooks(after, after, [], start_seq=0, ts=1.0)  # nothing new closed: no part_closed
    assert again == []
    blob = json.dumps([h for h in build_webhooks(before, after, trace, start_seq=0, ts=1.0)])
    assert '"answer"' not in blob and "quiz 1" not in blob


def test_part_closed_comes_after_every_per_step_type():
    before = oa_in_coding()
    after, trace = run_event(before, PartSubmitted(ts=V2_T0 + 100, part="coding", problem_index=0))
    trace[0]["effects"] += [{"type": "hr_reminder", "since": 5.0, "hours": 24},
                            {"type": "notify_hr", "kind": "disconnected", "message": "m"},
                            {"type": "timer_warning", "phase": "coding", "remaining_s": 100.0}]
    hooks = build_webhooks(before, after, trace, start_seq=0, ts=1.0)
    assert _types(hooks)[-1] == "session.part_closed"
    assert _types(hooks)[:-1] == ["session.notice", "session.hr_reminder", "session.progress"]


def test_part_closed_at_is_the_deadline_when_the_candidate_was_away():
    before = v2_apply(v2_ctx(make_spec("oa")), JOIN, PRECHECK)
    deadline = before.deadline
    away = v2_apply(before, CandidateLeft(ts=deadline - 30))
    after, hooks = _hooks(away, CandidateRejoined(ts=deadline + 200), start_seq=0)
    part_closed = [h for h in hooks if h["type"] == "session.part_closed"]
    assert [h["data"]["closed_at"] for h in part_closed] == [deadline]
    assert part_closed[0]["data"]["reason"] == "time_up" and part_closed[0]["ts"] == deadline + 200


def test_end_requested_state_change_reason():
    spec = make_spec("human")
    spec = spec.model_copy(update={"human": spec.human.model_copy(update={"start_section": "coding"})})
    before = v2_apply(v2_ctx(spec), JOIN, PRECHECK)
    after, hooks = _hooks(before, EndRequested(ts=V2_T0 + 400), start_seq=0)
    assert after.state == S.evaluating and after.end_reason == EndReason.end_requested
    assert _types(hooks) == ["session.state_changed", "session.progress", "session.part_closed"]
    assert hooks[0]["data"]["from"] == "in_coding" and hooks[0]["data"]["to"] == "evaluating"
    assert hooks[0]["data"]["reason"] == "end_requested" and "error_code" not in hooks[0]["data"]
    assert hooks[2]["data"] == {"part": "coding", "problem_index": 0, "problem_id": "h1", "version": 1,
                                "reason": "ended", "closed_at": V2_T0 + 400}
    assert [h["seq"] for h in hooks] == [1, 2, 3]


# ---------------------------------------------------------------------------
# session.checkpoint (spec 5.3, 6.3)
# ---------------------------------------------------------------------------

CHECKPOINT_KEYS = {"checkpoint_id", "session_id", "kind", "start_ts", "end_ts", "start_s", "end_s", "n_signals",
                   "superseded_by", "note"}


def _mark(kind="gaze_away", start=754.2, end=757.9, **over):
    from app.contracts import ProctorCheckpoint
    start_ts = V2_T0 + start
    fields = dict(checkpoint_id=f"{SID}:{kind}:{start_ts:.3f}", session_id=SID, kind=kind, start_ts=start_ts,
                  end_ts=V2_T0 + end, start_s=start, end_s=end, n_signals=6, note="Nhìn ra ngoài màn hình")
    return ProctorCheckpoint(**{**fields, **over})


def _marks(*cps, ts=V2_T0 + 800):
    from app.contracts import ProctorCheckpoints
    return ProctorCheckpoints(ts=ts, checkpoints=list(cps))


def test_checkpoint_webhook_only_for_new_or_changed():
    before = _screening_in_qa()
    a, b = _mark("gaze_away", 10, 14), _mark("tab_switch", 20, 22)
    after, hooks = _hooks(before, _marks(a, b))
    assert _types(hooks) == ["session.checkpoint", "session.checkpoint"]
    assert [h["data"]["checkpoint"]["checkpoint_id"] for h in hooks] == [a.checkpoint_id, b.checkpoint_id]
    assert [h["seq"] for h in hooks] == [5, 6]
    again, hooks = _hooks(after, _marks(a, b), start_seq=6)  # the same marks again: nothing new
    assert hooks == [] and again.webhook_seq == after.webhook_seq
    longer = a.model_copy(update={"end_s": 19.0, "end_ts": V2_T0 + 19.0, "n_signals": 9})
    new = _mark("paste", 30, 31)
    _, hooks = _hooks(after, _marks(a, longer, b, new), start_seq=6)  # a changed (last wins), b same, new is new
    assert [h["data"]["checkpoint"]["checkpoint_id"] for h in hooks] == [a.checkpoint_id, new.checkpoint_id]
    assert hooks[0]["data"]["checkpoint"]["end_s"] == 19.0 and hooks[0]["data"]["checkpoint"]["n_signals"] == 9
    assert [h["seq"] for h in hooks] == [7, 8]


def test_superseded_checkpoint_webhook_carries_the_pointer():
    before = _screening_in_qa()
    keep, merged = _mark("gaze_away", 10, 14), _mark("gaze_away", 16, 18)
    after, _ = _hooks(before, _marks(keep, merged))
    _, hooks = _hooks(after, _marks(merged.model_copy(update={"superseded_by": keep.checkpoint_id})), start_seq=6)
    assert len(hooks) == 1 and hooks[0]["data"]["checkpoint"]["superseded_by"] == keep.checkpoint_id


def test_checkpoint_webhook_has_no_candidate_text():
    before = _screening_in_qa()
    after, hooks = _hooks(before, _marks(_mark()))
    assert after.state == before.state
    assert _types(hooks) == ["session.checkpoint"]
    (hook,) = hooks
    assert set(hook["data"]) == {"checkpoint"}  # F24: exactly one key, the mark itself
    assert set(hook["data"]["checkpoint"]) == CHECKPOINT_KEYS
    assert hook["data"]["checkpoint"]["session_id"] == SID and hook["data"]["checkpoint"]["superseded_by"] is None
    assert hook["ts"] == V2_T0 + 800 and hook["event_id"] == f"{SID}:5"


def test_checkpoint_in_a_rejected_event_makes_no_webhook():
    before = _screening_in_qa()
    other = _mark(checkpoint_id="other:gaze_away:1.000", session_id="other")
    after, hooks = _hooks(before, _marks(_mark(), other))
    assert hooks == [] and after.proctor_checkpoints == []


def test_checkpoint_webhook_comes_after_part_closed():
    """F14: per-step types, then part_closed, then (T17) answer_recorded, then checkpoint."""
    before = v2_apply(v2_ctx(make_spec("oa")), JOIN, PRECHECK)
    after, trace = run_event(before, PartSubmitted(ts=V2_T0 + 70, part="quiz"))
    marked = after.model_copy(update={"proctor_checkpoints": [_mark()]})
    hooks = build_webhooks(before, marked, trace, start_seq=0, ts=V2_T0 + 70)
    assert _types(hooks) == ["session.state_changed", "session.progress", "session.part_closed", "session.checkpoint"]
    assert [h["seq"] for h in hooks] == [1, 2, 3, 4]


def test_worker_closed_and_recording_ready_make_no_webhook_and_no_url_leaks():
    from app.contracts import RecordingComposite, RecordingReady, RecordingTrack, WorkerClosed
    before = v2_ctx().model_copy(update={"state": S.evaluating, "deadline": None})
    _, hooks = _hooks(before, WorkerClosed(ts=V2_T0 + 900, job_id="AJ_1"))
    assert hooks == []
    rec = RecordingReady(ts=V2_T0 + 901, composite=RecordingComposite(url="https://rec.example/URL-SECRET", started_at=1.0),
                         tracks=[RecordingTrack(role="candidate", identity="c", name="n", url="https://rec.example/T-SECRET",
                                                started_at=1.0)])
    after, hooks = _hooks(before, rec)
    assert after.recording is not None and hooks == []
