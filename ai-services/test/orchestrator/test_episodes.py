"""Signals of one kind closer than the gap form one episode (P1, #25)."""

from app.contracts import InterviewState as S, ProctorSignal, SessionPhase, Severity, SignalReceived, SignalRecord
from app.proctor.episodes import merge_signals, opened_by_last
from test.orchestrator.factories import T0, apply, at_state


def _rec(kind, ts, phase=SessionPhase.quiz):
    return SignalRecord(signal=ProctorSignal(kind=kind, severity=Severity.high, ts=ts), phase=phase)


def test_signals_close_together_are_one_episode():
    eps = merge_signals([_rec("phone_detected", t) for t in (0, 0.25, 0.5, 9.0, 18.5)], gap_s=10)
    assert len(eps) == 1 and (eps[0].start_ts, eps[0].end_ts, eps[0].n_signals) == (0, 18.5, 5)


def test_a_gap_longer_than_10_seconds_opens_a_new_episode():
    eps = merge_signals([_rec("tab_switch", 0), _rec("tab_switch", 6), _rec("tab_switch", 16.5)], gap_s=10)
    assert [(e.start_ts, e.end_ts) for e in eps] == [(0, 6), (16.5, 16.5)]


def test_kinds_are_merged_separately():
    eps = merge_signals([_rec("tab_switch", 0), _rec("phone_detected", 1), _rec("tab_switch", 2)], gap_s=10)
    assert sorted((e.kind, e.n_signals) for e in eps) == [("phone_detected", 1), ("tab_switch", 2)]


def test_only_a_new_episode_is_reported_as_opened():
    recs = [_rec("tab_switch", 0)]
    assert [e.kind for e in opened_by_last(recs, 10)] == ["tab_switch"]
    recs.append(_rec("tab_switch", 6))
    assert opened_by_last(recs, 10) == []


def test_an_episode_keeps_the_phase_it_started_in():
    eps = merge_signals([_rec("gaze_away", 0, SessionPhase.qa), _rec("gaze_away", 5, SessionPhase.coding)], gap_s=10)
    assert eps[0].phase == SessionPhase.qa


def test_the_fsm_stores_every_signal_with_its_phase():
    sig = ProctorSignal(kind="tab_switch", severity=Severity.high, ts=T0 + 100)
    ctx = apply(at_state(S.in_quiz), SignalReceived(ts=T0 + 100, signal=sig))
    assert [(r.signal.kind, r.phase) for r in ctx.signals] == [("tab_switch", SessionPhase.quiz)]
