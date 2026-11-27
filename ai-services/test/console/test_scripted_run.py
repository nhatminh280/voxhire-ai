"""Console scripted run — the P10b question-engine gate (run_tests.sh leg).

Drives the REAL driver + transcript wiring against the bundled mock plan v2
(``mock/plan_data_scientist.json``) with a fake clock/session/room: a scripted
candidate timeline (real answers, babble, silence) must produce the planned
question order verbatim, exactly one re-prompt per skipped question, tagged
transcript turns flushed with additive tags, ``ui:phase_changed`` broadcasts,
and an LLM wrap-up at exhaustion — with the engine turned on purely through
the console metadata override chain (the settings default stays off).

Lives in ``test/console`` — outside pytest.ini testpaths — so it runs only via
the dedicated ``run_tests.sh`` leg, never inside the unit sweep.
"""

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

from app.agents.interview.legacy.engine import _build_driver
from app.agents.interview.room.wiring import _wire_transcript
from app.agents.interview.domain.pacing import PacingSignal
from app.agents.interview.domain.question_engine import WRAP_UP_INSTRUCTIONS
from app.agents.interview.domain.transcript_log import TranscriptLog
from app.agents.interview.lifecycle import load_mock_session

_PLAN_PATH = (
    Path(__file__).resolve().parents[2] / "mock" / "plan_data_scientist.json"
)

# Paced question texts, in the order the engine must ask them (quiz 2 + qa 3;
# intro/wrapup questions are NOT paced).
_QUIZ_1 = "In one sentence: what is data leakage in a validation setup?"
_QUIZ_2 = "Quick one: precision versus recall — when would you optimise recall?"
_QA_1 = (
    "A product team asks you to 'reduce churn'. How do you turn that into a "
    "modelling problem?"
)
_QA_2 = "How do you guard against data leakage in your validation setup?"
_QA_3 = "How do you explain an uncertain result to a non-technical stakeholder?"
_ALL_PACED = [_QUIZ_1, _QUIZ_2, _QA_1, _QA_2, _QA_3]

_INTRO = "Hello, I am your interviewer today. Let's get started."

# Deterministic interjection lines (the real data random.choice's).
_REPROMPT_LINE = "REPROMPT-LINE"
_SKIP_LINE = "SKIP-LINE"


class _Packet:
    def __init__(self, payload: dict) -> None:
        self.data = json.dumps(payload).encode()


class _ItemEvent:
    def __init__(self, role: str, content: str) -> None:
        self.item = SimpleNamespace(role=role, text_content=content)


class _SpeechHandle:
    def __init__(self, calls: list[str]) -> None:
        self._calls = calls

    async def wait_for_playout(self) -> None:
        self._calls.append("wait_for_playout")


class _FakeSession:
    def __init__(self) -> None:
        self.calls: list[str] = []
        self.handlers: dict[str, list] = {}

    def on(self, event: str):
        def _decorator(fn):
            self.handlers.setdefault(event, []).append(fn)
            return fn

        return _decorator

    def emit(self, event: str, ev) -> None:
        for fn in self.handlers.get(event, []):
            fn(ev)

    def emit_item(self, role: str, content: str) -> None:
        self.emit("conversation_item_added", _ItemEvent(role, content))

    def say(self, line: str, *, allow_interruptions: bool) -> _SpeechHandle:
        self.calls.append(f"say:{allow_interruptions}:{line}")
        return _SpeechHandle(self.calls)

    async def generate_reply(
        self, *, instructions: str, tool_choice: str
    ) -> None:
        self.calls.append(f"generate_reply:{tool_choice}:{instructions}")


class _FakeLocalParticipant:
    def __init__(self, room: "_FakeRoom", calls: list[str]) -> None:
        self._room = room
        self._calls = calls

    async def publish_data(
        self,
        payload: str,
        *,
        reliable: bool,
        destination_identities: list[str] | None = None,
    ) -> None:
        msg = json.loads(payload)
        self._room.published.append(msg)
        if msg.get("type") == "ui:phase_changed":
            self._calls.append(f"phase:{msg['event']}:{msg.get('question_id')}")


class _FakeRoom:
    def __init__(self, calls: list[str]) -> None:
        self.handlers: dict[str, list] = {}
        # Every publish_data payload, decoded (assert ui:transcript details).
        self.published: list[dict] = []
        self.local_participant = _FakeLocalParticipant(self, calls)

    def on(self, event: str):
        def _decorator(fn):
            self.handlers.setdefault(event, []).append(fn)
            return fn

        return _decorator

    def emit(self, event: str, packet) -> None:
        for fn in self.handlers.get(event, []):
            fn(packet)


class _FakeBackend:
    def __init__(self) -> None:
        self.appended: list[dict] = []

    async def append_transcript_turn(
        self,
        interview_id: str,
        role: str,
        content: str,
        ts: float | None = None,
        *,
        phase_id: str | None = None,
        question_id: str | None = None,
        kind: str | None = None,
        by: str | None = None,
    ) -> bool:
        # Mirrors BackendClient.append_transcript_turn exactly — P12 added
        # the skip attribution ``by``; a fake without it made every flush
        # raise TypeError (this gate lives outside pytest.ini testpaths, so
        # only run_tests.sh / CI ever saw it).
        self.appended.append(
            {
                "interview_id": interview_id,
                "role": role,
                "content": content,
                "ts": ts,
                "phase_id": phase_id,
                "question_id": question_id,
                "kind": kind,
                "by": by,
            }
        )
        return True


class _FakeNow:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t

    def advance(self, seconds: float) -> None:
        self.t += seconds


class _StubClock:
    def __init__(self, signal: PacingSignal) -> None:
        self._signal = signal

    def signal(self) -> PacingSignal:
        return self._signal

    def note_activity(self) -> None:
        pass


async def _wait_for_call(calls: list[str], prefix: str) -> None:
    async def _poll() -> None:
        while not any(call.startswith(prefix) for call in calls):
            await asyncio.sleep(0.001)

    await asyncio.wait_for(_poll(), timeout=2.0)


def _says(session: _FakeSession) -> list[str]:
    return [c for c in session.calls if c.startswith("say:")]


async def test_console_scripted_run_full_engine_flow(monkeypatch):
    import app.agents.interview.legacy.engine as engine_module

    monkeypatch.setattr(
        engine_module,
        "_REPROMPT_DATA",
        {"reprompt": {"en": [_REPROMPT_LINE]}, "skip": {"en": [_SKIP_LINE]}},
    )

    # The console path: mock plan + engine enabled purely via the metadata
    # override chain (settings default stays False — flag flip is user-side).
    plan, config = load_mock_session(
        _PLAN_PATH,
        interview_id="dev-console",
        metadata={
            "config": {
                "language": "en",
                "question_engine_enabled": True,
                "per_question_silence_sec": 2,
            }
        },
    )
    assert config.question_engine_enabled is True
    assert config.per_question_silence_sec == 2

    session = _FakeSession()
    room = _FakeRoom(session.calls)
    backend = _FakeBackend()
    transcript = TranscriptLog()
    clock = _StubClock(PacingSignal.ON_TRACK)
    closed = asyncio.Event()
    now = _FakeNow()

    driver = _build_driver(
        session, plan, config, closed, now=now
    )
    assert driver is not None  # mock plan v2 carries 5 paced questions
    # Entrypoint order (P11): the room is wired into the transcript publisher —
    # every finalized turn also streams to the room as ui:transcript.
    _wire_transcript(session, backend, "dev-console", transcript, clock, driver, room)
    driver.wire_room(room)

    # --- entrypoint order: intro verbatim first, then the engine asks Q1 ---
    session.say(_INTRO, allow_interruptions=True)
    session.emit_item("assistant", _INTRO)  # intro lands before the engine starts
    driver.start()
    await _wait_for_call(session.calls, f"say:True:{_QUIZ_1}")
    session.emit_item("assistant", _QUIZ_1)

    # --- Q1: real answer → reaction → Q2 ---
    session.emit_item(
        "user", "Leakage means validation data influences the training set."
    )
    session.emit_item("assistant", "Good definition.")
    await _wait_for_call(session.calls, f"say:True:{_QUIZ_2}")
    session.emit_item("assistant", _QUIZ_2)

    # --- Q2: babble, then silence → ONE re-prompt → silence → skip + Q3 ---
    session.emit_item("user", "uh")  # babble: untagged, never advances
    session.emit_item("assistant", "Take your time.")  # LLM reacts to babble
    now.advance(2.0)
    driver.tick()
    await _wait_for_call(session.calls, f"say:True:{_REPROMPT_LINE}")
    session.emit_item("assistant", _REPROMPT_LINE)
    now.advance(2.0)
    driver.tick()
    await _wait_for_call(session.calls, f"say:True:{_SKIP_LINE}")
    session.emit_item("assistant", _SKIP_LINE)
    await _wait_for_call(session.calls, f"say:True:{_QA_1}")
    session.emit_item("assistant", _QA_1)

    # --- Q3/Q4/Q5: real answers drive the engine forward ---
    session.emit_item(
        "user", "I frame churn as binary classification over a time window."
    )
    session.emit_item("assistant", "Solid framing.")
    await _wait_for_call(session.calls, f"say:True:{_QA_2}")
    session.emit_item("assistant", _QA_2)

    session.emit_item(
        "user", "Grouped splits by customer and a time-based cutoff."
    )
    session.emit_item("assistant", "Makes sense.")
    await _wait_for_call(session.calls, f"say:True:{_QA_3}")
    session.emit_item("assistant", _QA_3)

    # --- Q5 (last): real answer → exhaustion → reaction → LLM wrap-up ---
    session.emit_item(
        "user", "Plain language, ranges instead of exact numbers."
    )
    session.emit_item("assistant", "Very clear.")
    await _wait_for_call(session.calls, "generate_reply:none:")
    await _wait_for_call(session.calls, "phase:exhausted:qa-3")

    # The wrap-up instruction is the engine's, and it is the ONLY LLM call the
    # engine ever makes; the engine is done.
    assert f"generate_reply:none:{WRAP_UP_INSTRUCTIONS['en']}" in session.calls
    assert len(
        [c for c in session.calls if c.startswith("generate_reply:")]
    ) == 1
    assert driver.owns_wait() is False

    # Every planned question was asked verbatim, in plan order.
    asked = [c.split(":", 2)[2] for c in _says(session)]
    assert [t for t in asked if t in _ALL_PACED] == _ALL_PACED

    # Exactly one re-prompt for the one skipped question; no other skips.
    assert session.calls.count(f"say:True:{_REPROMPT_LINE}") == 1
    assert session.calls.count(f"say:True:{_SKIP_LINE}") == 1

    # ui:phase_changed broadcasts: the full transition sequence.
    phases = [c for c in session.calls if c.startswith("phase:")]
    assert phases == [
        "phase:ask:quiz-1",
        "phase:answered:quiz-1",
        "phase:ask:quiz-2",
        "phase:reprompted:quiz-2",
        "phase:skipped:quiz-2",
        "phase:ask:qa-1",
        "phase:answered:qa-1",
        "phase:ask:qa-2",
        "phase:answered:qa-2",
        "phase:ask:qa-3",
        "phase:answered:qa-3",
        "phase:exhausted:qa-3",
    ]

    # Transcript: intro untagged, every paced turn tagged, babble untagged,
    # the final reaction untagged (the engine is exhausted by then).
    await asyncio.sleep(0.05)  # drain the incremental flush tasks
    assert [(t.role, t.kind, t.question_id) for t in transcript.turns()] == [
        ("agent", None, None),            # intro (spoken pre-engine)
        ("agent", "ask", "quiz-1"),
        ("candidate", "answer", "quiz-1"),
        ("agent", "followup", "quiz-1"),
        ("agent", "ask", "quiz-2"),
        ("candidate", None, None),        # babble — never an answer
        ("agent", "followup", "quiz-2"),  # LLM reaction to the babble
        ("agent", "reprompt", "quiz-2"),
        ("agent", "skip", "quiz-2"),
        ("agent", "ask", "qa-1"),
        ("candidate", "answer", "qa-1"),
        ("agent", "followup", "qa-1"),
        ("agent", "ask", "qa-2"),
        ("candidate", "answer", "qa-2"),
        ("agent", "followup", "qa-2"),
        ("agent", "ask", "qa-3"),
        ("candidate", "answer", "qa-3"),
        ("agent", None, None),            # final reaction: engine exhausted
    ]

    # The flush chain carries the same tags to the backend, additively.
    assert len(backend.appended) == len(transcript.turns())
    assert [b["kind"] for b in backend.appended] == [
        t.kind for t in transcript.turns()
    ]
    assert [b["question_id"] for b in backend.appended] == [
        t.question_id for t in transcript.turns()
    ]
    assert all(b["interview_id"] == "dev-console" for b in backend.appended)

    # ui:transcript (P11): every finalized turn streams to the room — same
    # order, same roles, tags mirrored, and the SAME ts the backend flush
    # persisted (the join/reconnect backfill dedupe key).
    streams = [m for m in room.published if m.get("type") == "ui:transcript"]
    assert [(m["role"], m["text"]) for m in streams] == [
        (t.role, t.content) for t in transcript.turns()
    ]
    assert all(m["final"] is True for m in streams)
    assert [m.get("question_id") for m in streams] == [
        t.question_id for t in transcript.turns()
    ]
    assert [m["ts"] for m in streams] == [b["ts"] for b in backend.appended]
    # No interim publishes in a scripted run (no user_input_transcribed events).
    assert not any(m.get("final") is False for m in room.published)
