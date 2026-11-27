"""MicWatch (S2): the candidate's own mute / unmute, reported once per change."""

from app.agents.interview.mic_watch import MicWatch


def test_own_mute_and_unmute_are_reported():
    w = MicWatch()
    assert (w.muted(True), w.muted(True), w.muted(False)) == (True, None, False)


def test_unmute_without_own_mute_is_not_reported():
    assert MicWatch().muted(False) is None


def test_reset_forgets_state():
    w = MicWatch()
    assert w.muted(True) is True
    w.reset()
    assert w.muted(True) is True
