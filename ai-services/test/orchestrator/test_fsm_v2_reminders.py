"""v2: HR is reminded at 24 / 48 / 72 h while a session waits in awaiting_hr; at 336 h it cancels itself (spec 3.2, 3.6, 5.3)."""

from app.contracts import CandidateJoined, CandidateLeft, EndReason, NotifyHr, HrChoice, HrDecision, HrReminder, PrecheckResult, Tick
from app.orchestrator.config import TimingRules
from app.orchestrator.fsm import hr_reminder_due, transition
from test.orchestrator.factories import RULES, S, T0, V2_T0, apply, at_state, v2_apply, v2_ctx

H = 3600
A = V2_T0 + 300  # a no_show session reaches awaiting_hr here
JOIN = CandidateJoined(ts=V2_T0)
PRECHECK = PrecheckResult(ts=V2_T0 + 60, passed=True, consent=True)


def _awaiting():
    c = v2_apply(v2_ctx(), Tick(ts=A))
    assert c.state == S.awaiting_hr and c.awaiting_hr_since == A and c.hr_reminders_sent == 0
    return c


def _tick(c, ts):
    step = transition(c, Tick(ts=ts), RULES)
    assert step.rejected is None
    return step.ctx, [e for e in step.effects if e.type == "hr_reminder"]


def test_first_reminder_at_24h():
    c, got = _tick(_awaiting(), A + 24 * H)
    assert got == [HrReminder(since=A, hours=24)] and c.hr_reminders_sent == 1


def test_no_reminder_before_24h():
    c, got = _tick(_awaiting(), A + 24 * H - 1)
    assert got == [] and c.hr_reminders_sent == 0


def test_no_reminder_between_marks():
    c, _ = _tick(_awaiting(), A + 24 * H)
    for ts in (A + 30 * H, A + 48 * H - 1):  # after the 24 h mark, before the 48 h one
        c, got = _tick(c, ts)
        assert got == [] and c.hr_reminders_sent == 1
    c, got = _tick(c, A + 48 * H)
    assert got == [HrReminder(since=A, hours=48)] and c.hr_reminders_sent == 2


def test_three_reminders_then_none():
    c, seen = _awaiting(), []
    for mark in (24, 48, 72):
        c, got = _tick(c, A + mark * H)
        seen += got
    assert seen == [HrReminder(since=A, hours=h) for h in (24, 48, 72)]
    assert hr_reminder_due(c, RULES) == A + 336 * H  # no reminder left: the next thing due is the auto-cancel
    c, got = _tick(c, A + 272 * H)
    assert got == [] and c.hr_reminders_sent == 3 and c.state == S.awaiting_hr


def test_late_tick_sends_only_the_latest_mark():
    c, got = _tick(_awaiting(), A + 50 * H)
    assert got == [HrReminder(since=A, hours=48)] and c.hr_reminders_sent == 2
    assert hr_reminder_due(c, RULES) == A + 72 * H


def test_very_late_tick_sends_the_last_mark_once():
    c, got = _tick(_awaiting(), A + 300 * H)
    assert got == [HrReminder(since=A, hours=72)] and c.hr_reminders_sent == 3


def test_reminder_due_follows_the_count():
    c = _awaiting()
    assert hr_reminder_due(c, RULES) == A + 24 * H
    c = c.model_copy(update={"hr_reminders_sent": 1})
    assert hr_reminder_due(c, RULES) == A + 48 * H


def test_reminder_hours_are_a_rule():
    rules = TimingRules(hr_reminder_hours=(1, 5))
    c = _awaiting()
    assert hr_reminder_due(c, rules) == A + 1 * H
    step = transition(c, Tick(ts=A + 5 * H), rules)
    assert [e.hours for e in step.effects if e.type == "hr_reminder"] == [5]
    assert hr_reminder_due(step.ctx, rules) == A + 336 * H


def test_the_reminder_is_the_only_effect_of_its_tick():
    step = transition(_awaiting(), Tick(ts=A + 24 * H), RULES)
    assert [e.type for e in step.effects] == ["hr_reminder"]  # nothing else rides along; HR is not told again


def test_continue_resets_the_reminders():
    c = v2_apply(v2_ctx(), JOIN, PRECHECK, CandidateLeft(ts=V2_T0 + 100), Tick(ts=V2_T0 + 400))
    assert c.state == S.awaiting_hr and c.hr_reason == "candidate_left"
    c, got = _tick(c, V2_T0 + 400 + 50 * H)
    assert got[0].hours == 48 and c.hr_reminders_sent == 2
    t = V2_T0 + 400 + 51 * H
    c = v2_apply(c, HrDecision(ts=t, choice=HrChoice.continue_, actor="hr:u1"))
    assert c.state == S.disconnected and c.hr_reminders_sent == 0
    c = v2_apply(c, Tick(ts=t + RULES.rejoin_window_s))  # nobody came back: waits for HR again
    assert c.state == S.awaiting_hr and c.awaiting_hr_since == t + RULES.rejoin_window_s
    c, got = _tick(c, c.awaiting_hr_since + 24 * H)
    assert got == [HrReminder(since=t + RULES.rejoin_window_s, hours=24)] and c.hr_reminders_sent == 1


def test_reschedule_resets_the_reminders():
    c, _ = _tick(_awaiting(), A + 30 * H)
    assert c.hr_reminders_sent == 1
    t = A + 31 * H
    c = v2_apply(c, HrDecision(ts=t, choice=HrChoice.reschedule, actor="hr:u1", new_scheduled_at=t + 100 * H))
    assert c.state == S.scheduled and c.hr_reminders_sent == 0


def test_a_new_awaiting_hr_episode_starts_from_zero():
    c = _awaiting().model_copy(update={"hr_reminders_sent": 3})  # leftover from an episode that did not reset
    c = v2_apply(c, HrDecision(ts=A + 1, choice=HrChoice.reschedule, actor="hr:u1", new_scheduled_at=A + 100 * H))
    c = v2_apply(c, Tick(ts=A + 100 * H + RULES.late_window_s))
    assert c.state == S.awaiting_hr and c.hr_reminders_sent == 0


def test_v1_awaiting_hr_has_no_reminder():
    c = apply(at_state(S.in_qa), CandidateLeft(ts=T0 + 200), Tick(ts=T0 + 200 + RULES.rejoin_window_s))
    assert c.state == S.awaiting_hr and c.spec is None
    assert hr_reminder_due(c, RULES) is None
    step = transition(c, Tick(ts=(c.awaiting_hr_since or 0) + 100 * H), RULES)
    assert not [e for e in step.effects if e.type == "hr_reminder"]


def test_other_v2_states_have_no_reminder():
    assert hr_reminder_due(v2_ctx(), RULES) is None


def test_awaiting_hr_cancels_after_auto_cancel_hours():
    c = _awaiting()
    step = transition(c, Tick(ts=A + 336 * H), RULES)
    assert step.rejected is None
    assert step.ctx.state == S.canceled and step.ctx.end_reason == EndReason.hr_timeout
    assert [e for e in step.effects if e.type == "notify_hr"] == [
        NotifyHr(kind="canceled", message="Tự huỷ: HR không quyết định sau 14 ngày")]
    assert hr_reminder_due(step.ctx, RULES) is None  # nothing left due: the sweeper does not tick again
    assert transition(step.ctx, Tick(ts=A + 400 * H), RULES).effects == []


def test_due_after_last_reminder_is_auto_cancel():
    c, _ = _tick(_awaiting(), A + 72 * H)
    assert c.hr_reminders_sent == 3
    assert hr_reminder_due(c, RULES) == A + 336 * H
    assert hr_reminder_due(c, TimingRules(hr_auto_cancel_hours=100)) == A + 100 * H


def test_reminders_unchanged_before_auto_cancel():
    c, got = _tick(_awaiting(), A + 336 * H - 1)
    assert c.state == S.awaiting_hr and got == [HrReminder(since=A, hours=72)]
    c, got = _tick(c, A + 336 * H - 1)
    assert c.state == S.awaiting_hr and got == []


def test_cancel_wins_over_a_pending_reminder_on_a_very_late_tick():
    c = _awaiting()
    step = transition(c, Tick(ts=A + 500 * H), RULES)  # the server was down for weeks: just cancel
    assert step.ctx.state == S.canceled
    assert [e.type for e in step.effects] == ["notify_hr"]
