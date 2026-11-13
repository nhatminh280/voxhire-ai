"""The candidate's own microphone mute state (Dot 2, S2).

LiveKit reports every mute / unmute of the candidate's mic. Only a CHANGE of the candidate's own mute should
reach the Orchestrator: this pure class (no I/O) turns the raw events into those changes. The worker never
mutes the candidate's mic itself (proctoring is silent), so every event is the candidate's.
"""


class MicWatch:
    """Turns raw mute/unmute events into the candidate's own mute state."""

    def __init__(self) -> None:
        self._own = False  # the candidate's own mute, as last reported

    def muted(self, is_muted: bool) -> bool | None:
        """A mute (True) or unmute (False) was seen. Returns the new own-mute state to report, or None."""
        if is_muted:
            if not self._own:
                self._own = True
                return True
            return None
        if self._own:
            self._own = False
            return False
        return None

    def reset(self) -> None:
        """Forget the mute state (the candidate dropped; it is read again when they are back)."""
        self._own = False
