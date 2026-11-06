"""Episode-based proctoring policy for the Orchestrator path (Dot 2, S1).

The browser re-reports a persisting violation every ~5-8 s, so counting each signal (or each
spoken reminder) turns one long absence into five "violations". This pure class (no I/O, the
clock is passed in) groups signals into EPISODES: an episode ends when no signal arrives for
``gap_s``. Each new episode counts +1 at once; the cooldown (measured from the END of the last
reminder's playout) only delays the spoken reminder. A long episode gets one extra reminder.

The team's browser reports ONE ``tab_switch`` per absence and WILL send a ``tab_return``
info event once the candidate is back (issue #9, not shipped yet). With ``return_events`` on,
the extra reminder (and a start reminder that had to wait out the cooldown) is therefore
timer-driven (``next_due`` / ``on_timer``) and a ``tab_return`` (``on_return``) cancels it.
With it off (old browser, or a browser that does not send the return) only a repeating signal
can trigger the extra reminder, as before. The ending notice never waits for a timer or a
flag: an ending that came due while a reminder was playing is handed out by ``reminder_done``.
"""

from dataclasses import dataclass
from typing import Literal

EPISODE_GAP_S = 10.0  # silence of the signal stream that closes an episode (Claude chose)
LONG_EPISODE_S = 30.0  # an episode this long gets one extra reminder (Claude chose)

# Return-event kind -> the signal kind it ends (the browser reports it when the candidate is back).
RETURN_KINDS: dict[str, str] = {"tab_return": "tab_switch"}

# A return event that arrives this soon BEFORE its signal (relay reorder) still ends that episode.
EARLY_RETURN_S = 2.0

# The one extra reminder of a long episode, fixed text (spec S1), no leading interjection.
STILL_AWAY: dict[str, str] = {
    "vi": (
        "Bạn vẫn chưa quay lại buổi phỏng vấn. "
        "Mình nhắc lần nữa: quay lại tập trung giúp mình nhé."
    ),
    "en": (
        "You still haven't returned to the interview. "
        "One more reminder: please come back and focus now."
    ),
}


@dataclass(frozen=True)
class ProctorCue:
    """One spoken reminder the caller must play: ``kind`` is the kind that opened the episode."""

    kind: str
    count: int
    step: Literal["start", "still"]
    ending: bool


class ProctorEpisodes:
    """Groups proctoring signals into episodes and decides when to speak."""

    def __init__(
        self,
        *,
        end_after: int,
        cooldown_s: float,
        gap_s: float = EPISODE_GAP_S,
        long_s: float = LONG_EPISODE_S,
        return_events: bool = False,
        start_count: int = 0,
    ) -> None:
        self._end_after = end_after
        self._cooldown_s = cooldown_s
        self._gap_s = gap_s
        self._long_s = long_s
        self._return_events = return_events  # the browser sends a return event: timers are safe
        # episodes opened so far; a rejoining worker starts from the count saved in the room (R7)
        self.count = max(0, start_count)
        self._last: float | None = None  # time of the latest signal
        self._start = 0.0  # time of the first signal of the open episode
        self._kind = ""  # kind that opened the open episode
        self._last_own = 0.0  # time of the latest signal of that opening kind
        self._start_said = False
        self._still_said = False
        self._speaking = False  # a reminder holds the line
        self._ended = False  # the ending notice was handed out
        self._returned = False  # the open episode was ended by a return event
        self._early_return: float | None = None  # a return event that had no episode to end yet
        self._pending_end = False  # the end count came due while a reminder held the line
        self._quiet_until = 0.0  # no spoken reminder before this time

    def on_signal(self, kind: str, now: float) -> ProctorCue | None:
        """Take one high-severity signal; return the reminder to speak now, if any."""
        if self._ended:
            return None
        # A tab_switch after a return is a NEW absence whatever the gap (a re-leave counts again).
        releft = self._returned and kind == self._kind
        # One-shot tab signal: another kind that persists once the tab reminder is over and its
        # cooldown passed (the tab signal itself stopped) is a separate behaviour.
        drifted = (
            self._kind in RETURN_KINDS.values()
            and kind != self._kind
            and self._start_said
            and not self._speaking
            and now >= self._quiet_until
            and now - self._last_own > self._gap_s
        )
        if self._last is None or now - self._last > self._gap_s or releft or drifted:
            self.count += 1  # a new episode counts at once, even inside the cooldown
            self._start = now
            self._kind = kind
            self._last_own = now
            self._start_said = False
            self._still_said = False
            self._returned = False
        if kind == self._kind:
            self._last_own = now
            # a return event may have overtaken this signal in the relay
            if self._early_return is not None and kind in RETURN_KINDS.values():
                within = 0.0 <= now - self._early_return <= EARLY_RETURN_S
                self._returned = self._returned or within
                self._early_return = None
        self._last = now
        if self._speaking:
            if self.count >= self._end_after:
                self._pending_end = True  # do not lose the end: reminder_done hands it out
            return None
        if self.count >= self._end_after:  # the ending notice does not wait for the cooldown
            self._speaking = self._ended = True
            return ProctorCue(self._kind, self.count, "start", True)
        if now < self._quiet_until:
            return None
        if not self._start_said:
            self._start_said = True
            self._speaking = True
            return ProctorCue(self._kind, self.count, "start", False)
        if (
            not self._still_said
            and self._signal_proves_absence(kind)
            and not self._returned
            and now - self._start >= self._long_s
        ):
            self._still_said = True
            self._speaking = True
            return ProctorCue(self._kind, self.count, "still", False)
        return None

    def reminder_done(self, now: float) -> ProctorCue | None:
        """The reminder finished playing: the cooldown runs from here.

        Returns the ending cue when the end count came due while that reminder was playing.
        """
        self._speaking = False
        self._quiet_until = now + self._cooldown_s
        if self._pending_end and not self._ended:
            return self._ending_cue()
        return None

    def _ending_cue(self) -> ProctorCue:
        self._pending_end = False
        self._speaking = self._ended = True
        return ProctorCue(self._kind, self.count, "start", True)

    def _signal_proves_absence(self, kind: str) -> bool:
        """A tab episode is only kept alive by its own kind: a ``gaze_away`` says nothing about
        whether the candidate is back in the tab. Other episodes accept any kind (as before)."""
        return kind == self._kind or self._kind not in RETURN_KINDS.values()

    def on_return(self, kind: str, now: float) -> None:
        """Take a return event (e.g. ``tab_return``): the candidate is back, stop reminding.

        It only marks the open episode; the count and the ``gap_s`` grouping are untouched. A
        return with no matching episode is remembered for ``EARLY_RETURN_S`` (relay reorder).
        """
        if kind not in RETURN_KINDS:
            return
        if self._last is None or RETURN_KINDS[kind] != self._kind or self._returned:
            self._early_return = now  # no open episode to end: the signal may still be on its way
            return
        self._returned = True

    def next_due(self) -> float | None:
        """Monotonic time from which ``on_timer`` may return a cue, or None (nothing pending)."""
        if (
            not self._return_events
            or self._last is None
            or self._ended
            or self._returned
            or self._kind not in RETURN_KINDS.values()
        ):
            return None
        if not self._start_said:  # the episode opened during the cooldown / a playing reminder
            return self._quiet_until
        if not self._still_said:
            return max(self._start + self._long_s, self._quiet_until)
        return None

    def on_timer(self, now: float) -> ProctorCue | None:
        """Return the reminder that is due at ``now`` without a new signal, if any."""
        due = self.next_due()
        if due is None or self._speaking or now < due:
            return None
        if self.count >= self._end_after:  # never a plain reminder at the end count
            return self._ending_cue()
        self._speaking = True
        if not self._start_said:
            self._start_said = True
            return ProctorCue(self._kind, self.count, "start", False)
        self._still_said = True
        return ProctorCue(self._kind, self.count, "still", False)
