"""Episode-based proctoring policy for the Orchestrator path (Dot 2, S1).

The browser re-reports a persisting violation every ~5-8 s, so counting each signal (or each
spoken reminder) turns one long absence into five "violations". This pure class (no I/O, the
clock is passed in) groups signals into EPISODES: an episode ends when no signal arrives for
``gap_s``. Each new episode counts +1 at once; the cooldown (measured from the END of the last
reminder's playout) only delays the spoken reminder. A long episode gets one extra reminder.
"""

from dataclasses import dataclass
from typing import Literal

EPISODE_GAP_S = 10.0  # silence of the signal stream that closes an episode (Claude chose)
LONG_EPISODE_S = 30.0  # an episode this long gets one extra reminder (Claude chose)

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
    ) -> None:
        self._end_after = end_after
        self._cooldown_s = cooldown_s
        self._gap_s = gap_s
        self._long_s = long_s
        self.count = 0  # episodes opened so far
        self._last: float | None = None  # time of the latest signal
        self._start = 0.0  # time of the first signal of the open episode
        self._kind = ""  # kind that opened the open episode
        self._start_said = False
        self._still_said = False
        self._speaking = False  # a reminder holds the line
        self._ended = False  # the ending notice was handed out
        self._quiet_until = 0.0  # no spoken reminder before this time

    def on_signal(self, kind: str, now: float) -> ProctorCue | None:
        """Take one high-severity signal; return the reminder to speak now, if any."""
        if self._ended:
            return None
        if self._last is None or now - self._last > self._gap_s:
            self.count += 1  # a new episode counts at once, even inside the cooldown
            self._start = now
            self._kind = kind
            self._start_said = False
            self._still_said = False
        self._last = now
        if self._speaking:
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
        if not self._still_said and now - self._start >= self._long_s:
            self._still_said = True
            self._speaking = True
            return ProctorCue(self._kind, self.count, "still", False)
        return None

    def reminder_done(self, now: float) -> None:
        """The reminder finished playing: the cooldown runs from here."""
        self._speaking = False
        self._quiet_until = now + self._cooldown_s
