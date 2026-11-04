"""ProctorEpisodes: signals group into episodes; one reminder per episode, one extra when long (S1)."""

from app.agents.interview.proctor_policy import STILL_AWAY, ProctorCue, ProctorEpisodes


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
