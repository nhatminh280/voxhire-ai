"""The ten scenarios of the live-session suite, declared as data.

Each scenario is a list of steps the bot runs in one LiveKit room, and a name for its scorer in
``scoring.py``. The bot interprets these step kinds (see ``bot.Bot.step``):

  ("play", clip)                       play a clip on the mic and wait until it has been sent
  ("play", clip, {"proctor_lead": s})  same, and fire gaze_away ``s`` seconds before the clip ends
  ("sleep", s)
  ("proctor",)                         POST a gaze_away proctor event (what useProctoring.js sends)
  ("wait_thanks", timeout)             wait for the agent's closing line to start and end (the bot must not
                                       leave before it)
  ("wait_reply", k)                    wait until k more ``candidate turn answered`` lines are in the worker
                                       log (soft: gives up after 60 s), then until the agent has been quiet
                                       for 3.5 s
  ("wait_agent_start", timeout)        wait until the agent starts a new speech burst (fact: seen or not)
  ("noise", clip)                      play a noise clip now (fact: was the agent speaking)
  ("silence", timeout)                 say nothing until the agent speaks, then until it is quiet again
  ("until_state", state, clip, max)    answer with ``clip`` until the orchestrator reports ``state``
  ("wait_state", states, timeout)      wait for one of the states (the session has ended)

One scenario uses one main question as far as the plan lets it: the bot does not read the plan, it
answers whatever the agent asked, so a scenario's expectation never depends on the question text.

Proctoring is silent (the worker never speaks, mutes or ends because of a signal): S2-S4 keep their gaze_away
moments and check that nothing is said and the answer goes through. Session ``A`` holds S1-S9 (three gaze_away
posts; ``scoring.score_session`` also checks that the session was not ended by them) and ``B`` holds S10 (it
needs the candidate-questions part, so the Q&A has to end first).
"""
from __future__ import annotations

from dataclasses import dataclass

# gaze_away timing (seconds) the brief fixes.
S2_DELAY_AFTER_CLIP = 1.15
S3_LEAD_BEFORE_END = 2.0
S4_GAP_BETWEEN_CLIPS = 1.0


@dataclass(frozen=True)
class Scenario:
    id: str
    title: str
    session: str  # "A" | "B"
    steps: tuple
    clips: tuple[str, ...]  # spoken clips whose words must reach the transcript (see clips.TEXTS)
    signals: int = 0  # gaze_away posts the scenario makes


SCENARIOS: tuple[Scenario, ...] = (
    Scenario("S1", "normal long answer", "A",
             (("play", "long"), ("wait_reply", 1)), ("long",)),
    Scenario("S2", f"gaze_away {S2_DELAY_AFTER_CLIP} s after the answer, silent", "A",
             (("play", "long"), ("sleep", S2_DELAY_AFTER_CLIP), ("proctor",), ("wait_reply", 1)),
             ("long",), signals=1),
    Scenario("S3", f"gaze_away {S3_LEAD_BEFORE_END} s before the answer ends, silent", "A",
             (("play", "long", {"proctor_lead": S3_LEAD_BEFORE_END}), ("wait_reply", 1)),
             ("long",), signals=1),
    Scenario("S4", "answer with a pause (2 clips), gaze_away right after clip 2, silent", "A",
             (("play", "s4a"), ("sleep", S4_GAP_BETWEEN_CLIPS), ("play", "s4b"), ("proctor",),
              ("wait_reply", 1)),
             ("s4a", "s4b"), signals=1),
    Scenario("S5", "asks the meaning of a term before answering", "A",
             (("play", "s5"), ("wait_reply", 1)), ("s5",)),
    Scenario("S6", "silence after the agent's line", "A",
             (("silence", 55),), ()),
    Scenario("S7", "short noise while the agent speaks", "A",
             (("play", "long"), ("wait_agent_start", 45), ("sleep", 1.0), ("noise", "knock"), ("sleep", 1.0),
              ("noise", "burst"), ("wait_reply", 1)), ("long",)),
    Scenario("S8", "very short answer", "A",
             (("play", "s8"), ("wait_reply", 1)), ("s8",)),
    Scenario("S9", "half a sentence, resumed as the agent starts to speak", "A",
             (("play", "s9a"), ("wait_agent_start", 30), ("sleep", 0.3), ("play", "s9b"), ("wait_reply", 2)),
             ("s9a", "s9b")),
    Scenario("S10", "candidate's own questions: 2 fragments, then none left", "B",
             (("until_state", "in_closing", "long", 5), ("sleep", 1.0), ("play", "s10a"), ("sleep", 1.0),
              ("play", "s10b"), ("wait_reply", 1), ("play", "s10end"),
              ("wait_state", ("evaluating", "completed", "awaiting_hr", "awaiting_review"), 40), ("wait_thanks", 15)),
             ("s10a", "s10b", "s10end")),
)

BY_ID = {s.id: s for s in SCENARIOS}


def for_session(kind: str) -> tuple[Scenario, ...]:
    return tuple(s for s in SCENARIOS if s.session == kind)


def signals_in(kind: str) -> int:
    """Gaze_away posts a session makes (the session check wants at least three in session A)."""
    return sum(s.signals for s in for_session(kind))
