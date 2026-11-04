"""MicWatch (S2): which mic changes are the candidate's own, not the proctoring mute and its restore."""

from app.agents.interview.mic_watch import MicWatch


def test_own_mute_and_unmute_are_reported():
    w = MicWatch()
    assert (w.muted(True), w.muted(True), w.muted(False)) == (True, None, False)


def test_unmute_without_own_mute_is_not_reported():
    assert MicWatch().muted(False) is None


def test_proctor_mute_and_restore_are_not_reported():
    w = MicWatch()
    w.lock_changed(True)
    assert w.muted(True) is None
    w.lock_changed(False)
    assert w.muted(False) is None and w.muted(True) is True  # the restore, then a real own mute


def test_restore_seen_before_unlock_is_not_reported():
    w = MicWatch()
    w.lock_changed(True)
    results = [w.muted(True), w.muted(False)]
    w.lock_changed(False)
    results.append(w.muted(False))  # nothing is muted by the candidate: still silent
    assert results == [None, None, None]


def test_own_mute_before_reminder_survives_restore():
    w = MicWatch()
    assert w.muted(True) is True
    w.lock_changed(True)
    w.lock_changed(False)
    assert w.muted(False) is False  # the candidate unmutes: reported (no worker mute event came)


def test_lock_start_forgets_a_stale_forced_flag():
    w = MicWatch()
    w.lock_changed(True)
    w.muted(True)  # forced, the restore never came
    w.lock_changed(False)
    w.lock_changed(True)  # next reminder
    w.lock_changed(False)
    assert w.muted(True) is True  # an own mute is not swallowed as a restore


def test_reset_forgets_state():
    w = MicWatch()
    assert w.muted(True) is True
    w.reset()
    assert w.muted(True) is True


def test_is_proctor_event_matches_what_muted_swallows():
    w = MicWatch()
    assert (w.is_proctor_event(True), w.is_proctor_event(False)) == (False, False)  # nothing locked
    w.lock_changed(True)
    assert w.is_proctor_event(True) is True  # the worker's mute
    w.muted(True)
    w.lock_changed(False)
    assert w.is_proctor_event(False) is True  # its restore, after the lock
    assert w.is_proctor_event(True) is False  # a real own mute is not one
    w.muted(False)
    assert w.is_proctor_event(False) is False  # restore consumed; a duplicate unmute is plain
