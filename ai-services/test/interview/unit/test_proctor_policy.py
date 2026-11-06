"""ProctorEpisodes: signals group into episodes; one reminder per episode, one extra when long (S1)."""

import pytest

from app.agents.interview.proctor_policy import (
    EARLY_RETURN_S,
    STILL_AWAY,
    ProctorCue,
    ProctorEpisodes,
)


def P(**kw) -> ProctorEpisodes:
    return ProctorEpisodes(end_after=5, cooldown_s=15.0, **kw)


def run(p: ProctorEpisodes, signals, playout_s: float = 9.0):
    """Feed ``[(t, kind)]`` in time order; each cue plays ``playout_s`` seconds.

    Returns ``[(t, step, count, ending)]``.
    """
    out = []
    done_at: float | None = None
    for t, kind in signals:
        if done_at is not None and t >= done_at:
            p.reminder_done(done_at)
            done_at = None
        cue = p.on_signal(kind, t)
        if cue is not None:
            assert done_at is None  # never a cue while one is playing
            out.append((t, cue.step, cue.count, cue.ending))
            done_at = t + playout_s
    return out


def test_still_away_lines_exist_for_both_languages():
    assert set(STILL_AWAY) == {"vi", "en"} and all(STILL_AWAY.values())


def test_cue_is_frozen_value():
    assert ProctorCue("tab_switch", 1, "start", False) == ProctorCue("tab_switch", 1, "start", False)


def test_long_away_75s_is_one_episode_one_extra_reminder():
    sig = [(float(t), "tab_switch") for t in range(0, 73, 6)]
    sig += [(24.9, "gaze_away"), (32.9, "gaze_away"), (38.1, "gaze_away")]
    p = P()
    assert run(p, sorted(sig)) == [(0.0, "start", 1, False), (30.0, "still", 1, False)]
    assert p.count == 1


def test_short_leaves_far_apart_are_separate_episodes():
    p = P()
    out = run(p, [(0.0, "tab_switch"), (40.0, "tab_switch"), (80.0, "gaze_away")])
    assert out == [(0.0, "start", 1, False), (40.0, "start", 2, False), (80.0, "start", 3, False)]
    assert p.count == 3


def test_releave_inside_cooldown_is_a_new_episode():
    p = P()
    # first reminder 0-9 (cooldown to 24); leave again at 20 (new episode, silent); still away at 26
    out = run(p, [(0.0, "tab_switch"), (20.0, "tab_switch"), (26.0, "tab_switch")])
    assert out == [(0.0, "start", 1, False), (26.0, "start", 2, False)]
    assert p.count == 2


def test_releave_back_before_cooldown_counts_silently():
    p = P()
    assert run(p, [(0.0, "tab_switch"), (20.0, "tab_switch")]) == [(0.0, "start", 1, False)]
    assert p.count == 2


def test_fifth_episode_ending_ignores_cooldown():
    p = P()
    sig = [(60.0 * i, "tab_switch") for i in range(4)] + [(195.0, "tab_switch")]
    # episode 4 reminder ends at 189 (cooldown to 204); episode 5 opens at 195, inside it
    out = run(p, sig)
    assert out[-1] == (195.0, "start", 5, True) and p.count == 5


def test_signals_while_speaking_never_cue():
    assert run(P(), [(0.0, "tab_switch"), (3.0, "gaze_away")]) == [(0.0, "start", 1, False)]


def test_extra_reminder_waits_for_cooldown():
    sig = [(float(t), "tab_switch") for t in range(0, 61, 6)]
    out = run(P(), sig, playout_s=25.0)
    assert out == [(0.0, "start", 1, False), (42.0, "still", 1, False)]


def test_fifth_episode_is_the_ending_notice():
    p = P()
    out = run(p, [(60.0 * i, "tab_switch") for i in range(5)])
    assert out[-1] == (240.0, "start", 5, True)
    p.reminder_done(249.0)
    assert p.on_signal("tab_switch", 400.0) is None
    assert p.on_signal("tab_switch", 406.0) is None


def test_no_extra_reminder_on_the_ending_episode():
    p = P()
    sig = [(60.0 * i, "tab_switch") for i in range(4)]
    sig += [(240.0 + 6 * i, "tab_switch") for i in range(11)]  # episode 5 lasts 60 s
    out = run(p, sig)
    assert [c for c in out if c[1] == "still" and c[2] == 5] == []
    assert out[-1][3] is True


def test_cue_carries_the_kind_that_opened_the_episode():
    p = P()
    assert p.on_signal("gaze_away", 0.0).kind == "gaze_away"
    p.reminder_done(9.0)
    # tab_switch joins the same episode; the extra reminder still names the opening kind
    for t in (6.0, 12.0, 18.0, 24.0):
        assert p.on_signal("tab_switch", t) is None
    still = p.on_signal("tab_switch", 30.0)
    assert still == ProctorCue("gaze_away", 1, "still", False)


# ---------- R6: one-shot tab_switch + tab_return, timer-driven reminders ----------

def PR(**kw) -> ProctorEpisodes:
    """Policy for a browser that sends ``tab_return`` (``return_events`` on), long_s 30."""
    return ProctorEpisodes(end_after=5, cooldown_s=15.0, long_s=30.0, return_events=True, **kw)


def test_other_kind_does_not_trigger_still():
    p = P()
    cue = p.on_signal("tab_switch", 0.0)
    assert cue is not None and cue.step == "start"
    p.reminder_done(3.0)  # quiet until 18
    for t in (5.0, 10.0, 15.0):  # inside the cooldown: absorbed by the tab episode
        assert p.on_signal("gaze_away", t) is None
    assert p.count == 1


@pytest.mark.parametrize("flag", [False, True])
def test_gaze_after_the_tab_cooldown_is_its_own_episode(flag):
    p = ProctorEpisodes(end_after=5, cooldown_s=15.0, long_s=30.0, return_events=flag)
    p.on_signal("tab_switch", 0.0)
    p.reminder_done(3.0)  # quiet until 18
    assert p.on_signal("gaze_away", 5.0) is None and p.count == 1
    assert p.on_signal("gaze_away", 12.0) is None and p.count == 1
    cue = p.on_signal("gaze_away", 20.0)  # the one-shot tab signal is long gone
    assert cue == ProctorCue("gaze_away", 2, "start", False)
    assert p.count == 2


def test_gaze_does_not_split_a_tab_episode_whose_tab_signal_still_repeats():
    p = P()
    p.on_signal("tab_switch", 0.0)
    p.reminder_done(3.0)
    for t in (6.0, 12.0, 18.0):  # the old browser keeps re-reporting the tab
        p.on_signal("tab_switch", t)
    assert p.on_signal("gaze_away", 20.0) is None
    assert p.count == 1


def test_gaze_while_the_tab_reminder_plays_is_absorbed():
    p = P()
    p.on_signal("tab_switch", 0.0)  # the start reminder holds the line
    assert p.on_signal("gaze_away", 5.0) is None and p.count == 1


def test_gaze_after_the_tab_cooldown_can_end_the_interview():
    p = ProctorEpisodes(end_after=2, cooldown_s=15.0)
    p.on_signal("tab_switch", 0.0)
    p.reminder_done(3.0)
    assert p.on_signal("gaze_away", 20.0) == ProctorCue("gaze_away", 2, "start", True)


def test_same_kind_repeat_still_works():
    p = P()
    out = run(p, [(float(t), "tab_switch") for t in range(0, 61, 6)])
    assert [(t, step) for t, step, _, _ in out if step == "still"] == [(30.0, "still")]


def test_returned_episode_never_still():
    control = PR()  # no return: the timer owes the extra reminder
    control.on_signal("tab_switch", 0.0)
    control.reminder_done(3.0)
    assert control.next_due() == 30.0
    p = PR()
    p.on_signal("tab_switch", 0.0)
    p.reminder_done(3.0)
    p.on_return("tab_return", 8.0)
    assert p.next_due() is None and p.on_timer(31.0) is None
    assert p.count == 1  # a return does not change the count


def test_releave_after_return_is_a_new_episode():
    p = PR()
    p.on_signal("tab_switch", 0.0)
    p.reminder_done(3.0)  # quiet until 18
    p.on_return("tab_return", 5.0)
    assert p.on_signal("tab_switch", 8.0) is None  # gap 8 <= 10, still a NEW episode (cooldown)
    assert p.count == 2
    assert p.next_due() == 18.0
    assert p.on_timer(18.0) == ProctorCue("tab_switch", 2, "start", False)
    p.reminder_done(20.0)
    assert p.next_due() == 38.0  # still: 8 + 30


def test_releave_after_return_counts_even_with_return_events_off():
    p = P()
    p.on_signal("tab_switch", 0.0)
    p.reminder_done(3.0)
    p.on_return("tab_return", 5.0)
    p.on_signal("tab_switch", 8.0)
    assert p.count == 2


def test_other_kind_after_return_keeps_the_gap_rule():
    p = PR()
    p.on_signal("tab_switch", 0.0)
    p.reminder_done(3.0)
    p.on_return("tab_return", 5.0)
    p.on_signal("gaze_away", 8.0)
    assert p.count == 1


def test_early_return_marks_the_next_tab_switch_returned():
    p = PR()
    p.on_return("tab_return", 0.0)  # the return overtook its tab_switch in the relay
    cue = p.on_signal("tab_switch", 0.5)
    assert cue == ProctorCue("tab_switch", 1, "start", False)
    p.reminder_done(3.0)
    assert p.next_due() is None  # no timer for an episode that is already over


def test_early_return_works_for_a_later_absence_too():
    p = PR()
    p.on_signal("tab_switch", 0.0)
    p.reminder_done(3.0)
    p.on_return("tab_return", 5.0)  # absence 1 over
    p.on_return("tab_return", 60.0)  # absence 2's return overtook its tab_switch
    cue = p.on_signal("tab_switch", 60.1)
    assert cue == ProctorCue("tab_switch", 2, "start", False)
    p.reminder_done(62.0)
    assert p.next_due() is None  # already returned: no timer, no still


def test_early_return_after_a_return_marks_the_next_re_leave():
    p = PR()
    p.on_signal("tab_switch", 0.0)
    p.reminder_done(3.0)
    p.on_return("tab_return", 5.0)
    p.on_return("tab_return", 6.0)  # nothing open to end: remembered
    p.on_signal("tab_switch", 7.0)  # re-leave after the return: new episode, already returned
    assert p.count == 2 and p.next_due() is None


def test_early_return_expires_after_two_seconds():
    p = PR()
    p.on_return("tab_return", 0.0)
    p.on_signal("tab_switch", EARLY_RETURN_S + 0.5)
    p.reminder_done(5.0)
    assert p.next_due() == EARLY_RETURN_S + 0.5 + 30.0


@pytest.mark.parametrize("flag", [False, True])
def test_ending_swallowed_while_speaking_fires_after_done(flag):
    p = ProctorEpisodes(end_after=2, cooldown_s=15.0, return_events=flag)
    assert p.on_signal("tab_switch", 0.0) == ProctorCue("tab_switch", 1, "start", False)
    assert p.on_signal("tab_switch", 12.0) is None  # episode 2 opens while the line is busy
    assert p.count == 2
    assert p.reminder_done(15.0) == ProctorCue("tab_switch", 2, "start", True)
    assert p.next_due() is None and p.on_timer(99.0) is None  # nothing after the ending notice
    assert p.on_signal("tab_switch", 30.0) is None
    assert p.reminder_done(20.0) is None


def test_reminder_done_without_pending_end_returns_none():
    p = P()
    p.on_signal("tab_switch", 0.0)
    assert p.reminder_done(3.0) is None


def test_on_timer_never_gives_a_plain_start_at_the_end_count():
    p = ProctorEpisodes(end_after=2, cooldown_s=15.0, return_events=True)
    p.on_signal("tab_switch", 0.0)
    p.reminder_done(3.0)
    p.count = 2  # defensive: the count reached the limit without the ending being handed out
    assert p.on_timer(30.0) == ProctorCue("tab_switch", 2, "start", True)
    assert p.next_due() is None


def test_next_due_none_without_return_events():
    p = P()  # default flag
    assert p.next_due() is None  # no episode
    p.on_signal("tab_switch", 0.0)
    assert p.next_due() is None  # speaking
    p.reminder_done(3.0)
    assert p.next_due() is None  # open episode, flag off
    p.on_return("tab_return", 5.0)
    assert p.next_due() is None


def test_next_due_none_without_return_events_in_cooldown_and_after_ending():
    p = ProctorEpisodes(end_after=3, cooldown_s=15.0)
    p.on_signal("tab_switch", 0.0)
    p.reminder_done(3.0)  # quiet until 18
    assert p.on_signal("tab_switch", 12.0) is None  # episode 2 opens inside the cooldown
    assert p.count == 2 and p.next_due() is None  # start not said, flag off: no timer
    cue = p.on_signal("tab_switch", 40.0)  # episode 3 reaches end_after: the ending cue
    assert cue is not None and cue.ending
    assert p.next_due() is None  # ended


def test_timer_still_after_long_s():
    p = PR()
    cue = p.on_signal("tab_switch", 0.0)
    assert cue == ProctorCue("tab_switch", 1, "start", False)
    p.reminder_done(3.0)
    assert p.next_due() == 30.0
    assert p.on_timer(29.9) is None
    assert p.on_timer(30.0) == ProctorCue("tab_switch", 1, "still", False)
    assert p.next_due() is None
    p.reminder_done(33.0)
    assert p.next_due() is None and p.on_timer(99.0) is None


def test_timer_respects_cooldown():
    p = PR()
    p.on_signal("tab_switch", 0.0)
    p.reminder_done(25.0)  # a slow playout: quiet until 40
    assert p.next_due() == 40.0
    assert p.on_timer(39.0) is None
    assert p.on_timer(40.0) is not None


def test_return_cancels_timer():
    p = PR()
    p.on_signal("tab_switch", 0.0)
    p.reminder_done(3.0)
    p.on_return("tab_return", 20.0)
    assert p.next_due() is None
    assert p.on_timer(31.0) is None


def test_deferred_start_after_cooldown():
    p = PR()
    p.on_signal("tab_switch", 0.0)
    p.reminder_done(3.0)  # quiet until 18
    p.on_return("tab_return", 4.0)
    assert p.on_signal("tab_switch", 16.0) is None  # episode 2, inside the cooldown
    assert p.count == 2
    assert p.next_due() == 18.0
    assert p.on_timer(17.9) is None
    assert p.on_timer(18.0) == ProctorCue("tab_switch", 2, "start", False)
    p.reminder_done(21.0)
    assert p.next_due() == 46.0  # still: 16 + 30


def test_deferred_start_cancelled_by_return():
    p = PR()
    p.on_signal("tab_switch", 0.0)
    p.reminder_done(3.0)
    p.on_return("tab_return", 4.0)
    p.on_signal("tab_switch", 16.0)
    p.on_return("tab_return", 17.0)
    assert p.next_due() is None and p.on_timer(18.0) is None


def test_on_timer_none_while_speaking():
    p = PR()
    p.on_signal("tab_switch", 0.0)  # the start reminder holds the line
    assert p.on_timer(100.0) is None
    p.reminder_done(3.0)
    assert p.on_timer(100.0) is not None  # now the still cue is due


def test_unknown_return_kind_noop():
    p = PR()
    p.on_return("tab_return", 1.0)  # no open episode
    p.on_signal("tab_switch", 5.0)
    p.reminder_done(8.0)
    p.on_return("gaze_back", 9.0)  # unknown kind
    assert p.next_due() == 35.0
    assert p.count == 1


def test_return_of_another_kind_does_not_end_the_episode():
    p = PR()
    p.on_signal("gaze_away", 0.0)  # a gaze episode is not ended by tab_return
    p.reminder_done(3.0)
    p.on_return("tab_return", 5.0)
    assert p.on_signal("gaze_away", 31.0) is not None  # a signal-driven still still works


def test_timer_only_for_tab_switch_episodes():
    p = PR()
    p.on_signal("gaze_away", 0.0)
    p.reminder_done(3.0)
    assert p.next_due() is None


# ---------- R7: the count survives a reload (start_count) ----------

def test_episodes_start_from_saved_count():
    p = P(start_count=3)
    assert p.count == 3
    first = p.on_signal("tab_switch", 0.0)
    assert (first.count, first.ending) == (4, False)
    p.reminder_done(9.0)
    second = p.on_signal("tab_switch", 40.0)  # a new episode (gap > EPISODE_GAP_S)
    assert (second.count, second.ending) == (5, True)


def test_episodes_rejoin_after_enough_violations_ends_on_first_signal():
    p = P(start_count=5)  # the room already holds the end count
    cue = p.on_signal("gaze_away", 0.0)
    assert cue is not None and cue.ending and cue.step == "start" and cue.count == 6


def test_episodes_default_start_count_is_zero():
    assert P().count == 0
