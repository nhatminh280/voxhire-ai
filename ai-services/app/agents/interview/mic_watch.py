"""Which microphone changes belong to the candidate (Dot 2, S2).

The worker itself mutes the candidate's mic around a proctoring reminder and restores it after, and
LiveKit reports both. Only the candidate's OWN mute should reach the Orchestrator. This pure class (no
I/O) tells them apart: the worker says when its lock is on, a mute inside the lock is the worker's, and
the first unmute after a worker mute is its restore, whether it arrives inside or after the lock.
A candidate who muted themselves before the reminder is still muted after it (the browser keeps that
state on restore), so their unmute is reported.
"""


class MicWatch:
    """Turns raw mute/unmute events plus the proctoring lock into the candidate's own mute state."""

    def __init__(self) -> None:
        self._locked = False  # the worker's proctoring mute/restore is in progress
        self._forced = False  # the worker muted the mic and its restore has not been seen yet
        self._own = False  # the candidate's own mute, as last reported

    def lock_changed(self, locked: bool) -> None:
        """The worker starts (True) or finishes (False) a proctoring mute/restore."""
        self._locked = locked
        if locked:
            self._forced = False  # a restore that never came must not swallow a later real unmute

    def muted(self, is_muted: bool) -> bool | None:
        """A mute (True) or unmute (False) was seen. Returns the new own-mute state to report, or None."""
        if is_muted:
            if self._locked:
                self._forced = True  # the worker's mute
                return None
            if not self._own:
                self._own = True
                return True
            return None
        if self._forced:
            self._forced = False  # the worker's restore, inside or after the lock
            return None
        if self._own:
            self._own = False
            return False
        return None

    def is_proctor_event(self, is_muted: bool) -> bool:
        """True when `muted(is_muted)` would swallow this event as the worker's own mute or restore. Read-only."""
        return self._locked if is_muted else self._forced

    def reset(self) -> None:
        """Forget the mute state (the candidate dropped; it is read again when they are back)."""
        self._forced = False
        self._own = False
