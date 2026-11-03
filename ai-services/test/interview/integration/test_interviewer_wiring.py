"""Integration tests for agent wiring (requires livekit-agents installed).

These exercise the seam between our domain prompt and the LiveKit Agent object,
without a live room or audio.
"""

import asyncio
import json
import time
from types import SimpleNamespace

from app.agents.interview.workflow import build_interviewer_agent
from app.agents.interview.agent import (
    QuestionEngineDriver,
    _build_driver,
    _build_turn_handling,
    _run_pacing,
    _wire_proctoring,
    _wire_transcript,
)
from app.agents.interview.domain.pacing import PacingSignal
from app.agents.interview.domain.plan_models import (
    InterviewPlan,
    PlanPhase,
    PlanQuestion,
)
from app.agents.interview.domain.prompts import build_system_prompt
from app.agents.interview.domain.question_engine import (
    WRAP_UP_INSTRUCTIONS,
    QuestionEngine,
)
from app.agents.interview.domain.session_config import SessionConfig
from app.agents.interview.domain.transcript_log import TranscriptLog


class _Packet:
    def __init__(self, payload: dict) -> None:
        self.data = json.dumps(payload).encode()


class _ItemEvent:
    """A conversation_item_added event fake (role + text_content)."""

    def __init__(self, role: str, content: str) -> None:
        self.item = SimpleNamespace(role=role, text_content=content)


class _SpeechHandle:
    def __init__(
        self, calls: list[str], gate: asyncio.Event | None = None
    ) -> None:
        self._calls = calls
        self._gate = gate

    async def wait_for_playout(self) -> None:
        self._calls.append("wait_for_playout")
        if self._gate is not None:
            # Hold the playout open (a reminder mid-speech) until released.
            await self._gate.wait()


class _FakeSession:
    def __init__(self) -> None:
        self.calls: list[str] = []
        self.handlers: dict[str, list] = {}
        # When set, every say() handle blocks on it — used to freeze a
        # proctoring reminder mid-playout so pause/resume is observable.
        self.playout_gate: asyncio.Event | None = None

    def on(self, event: str):
        def _decorator(fn):
            self.handlers.setdefault(event, []).append(fn)
            return fn

        return _decorator

    def emit(self, event: str, ev) -> None:
        for fn in self.handlers.get(event, []):
            fn(ev)

    def clear_user_turn(self) -> None:
        self.calls.append("clear_user_turn")

    async def interrupt(self, *, force: bool = False) -> None:
        self.calls.append(f"interrupt:{force}")

    def say(self, line: str, *, allow_interruptions: bool) -> _SpeechHandle:
        self.calls.append(f"say:{allow_interruptions}:{line}")
        return _SpeechHandle(self.calls, self.playout_gate)

    async def generate_reply(
        self, *, instructions: str, tool_choice: str
    ) -> None:
        self.calls.append(f"generate_reply:{tool_choice}:{instructions}")


class _FakeLocalParticipant:
    def __init__(self, room: "_FakeRoom", calls: list[str], ack_mute: bool) -> None:
        self._room = room
        self._calls = calls
        self._ack_mute = ack_mute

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
            return
        if msg.get("type") == "ui:transcript":
            self._calls.append(
                f"ui:transcript:{msg['role']}:{msg['final']}:{msg['text']}"
            )
            return
        self._calls.append(
            f"publish:{msg['action']}:{reliable}:"
            f"{','.join(destination_identities or [])}"
        )
        if msg["action"] == "mute" and self._ack_mute:
            self._room.emit(
                "data_received",
                _Packet(
                    {
                        "type": "control:mic_ack",
                        "action": "mute",
                        "lock_id": msg["lock_id"],
                        "ok": True,
                    }
                ),
            )


class _FakeRoom:
    def __init__(self, calls: list[str], *, ack_mute: bool = True) -> None:
        self.handlers: dict[str, list] = {}
        # Every publish_data payload, decoded (assert payload details directly).
        self.published: list[dict] = []
        self.local_participant = _FakeLocalParticipant(self, calls, ack_mute)

    def on(self, event: str):
        def _decorator(fn):
            self.handlers.setdefault(event, []).append(fn)
            return fn

        return _decorator

    def emit(self, event: str, packet) -> None:
        for fn in self.handlers.get(event, []):
            fn(packet)


class _FakeContext:
    def __init__(self, room: _FakeRoom) -> None:
        self.room = room


class _FakeBackend:
    def __init__(self) -> None:
        self.appended: list[dict] = []

    async def end_interview(self, _interview_id: str) -> None:
        raise AssertionError("first proctoring reminder should not end interview")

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
    ) -> bool:
        self.appended.append(
            {
                "interview_id": interview_id,
                "role": role,
                "content": content,
                "ts": ts,
                "phase_id": phase_id,
                "question_id": question_id,
                "kind": kind,
            }
        )
        return True


class _FakeNow:
    """Controllable monotonic clock (the engine/PacingClock ``now`` idiom)."""

    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t

    def advance(self, seconds: float) -> None:
        self.t += seconds


class _StubClock:
    """PacingClock stub: a fixed signal, activity is a no-op."""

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

    await asyncio.wait_for(_poll(), timeout=1.0)


def test_build_interviewer_agent_embeds_plan_in_instructions():
    plan = InterviewPlan(
        interview_brief="Candidate worked on Kafka internals. Ask: Explain ISR.",
        evaluation_brief="Score Kafka depth.",
        assignment_brief="Build a small streaming dashboard.",
    )
    cfg = SessionConfig(interview_id="iv")

    agent = build_interviewer_agent(plan, cfg, mcp_servers=[])

    assert "Kafka internals" in agent.instructions
    assert "Explain ISR." in agent.instructions
    assert "English" in agent.instructions

def test_vietnamese_turn_handling_uses_vad_and_configured_silence():
    cfg = SessionConfig(
        interview_id="iv",
        language="vi",
        silence_threshold_ms=1500,
        barge_in=True,
    )

    opts = _build_turn_handling(cfg)

    assert opts["turn_detection"] == "vad"
    assert opts["endpointing"]["min_delay"] == 1.5
    assert opts["interruption"]["enabled"] is True
    assert opts["preemptive_generation"]["enabled"] is False


async def test_proctoring_warning_mutes_mic_before_speaking():
    session = _FakeSession()
    room = _FakeRoom(session.calls)
    ctx = _FakeContext(room)
    closed = asyncio.Event()
    reminding = asyncio.Event()

    _wire_proctoring(
        session, ctx, closed, reminding, _FakeBackend(), "iv-1", "vi"
    )

    room.emit(
        "data_received",
        _Packet({"type": "proctor:violation", "kind": "phone_detected", "severity": "high"}),
    )
    await _wait_for_call(session.calls, "publish:restore")

    assert session.calls[0] == "publish:mute:True:candidate-iv-1"
    assert session.calls[1] == "clear_user_turn"
    assert session.calls[2] == "interrupt:True"
    assert session.calls[3].startswith("say:False:")
    assert session.calls[4] == "wait_for_playout"
    assert session.calls[5] == "clear_user_turn"
    assert session.calls[6] == "publish:restore:True:candidate-iv-1"


async def test_proctoring_warning_continues_when_mic_ack_times_out(monkeypatch):
    import app.agents.interview.agent as agent_module

    monkeypatch.setattr(agent_module, "_PROCTOR_MIC_ACK_TIMEOUT", 0.001)
    session = _FakeSession()
    room = _FakeRoom(session.calls, ack_mute=False)
    ctx = _FakeContext(room)

    _wire_proctoring(
        session, ctx, asyncio.Event(), asyncio.Event(), _FakeBackend(), "iv-1", "vi"
    )

    room.emit(
        "data_received",
        _Packet({"type": "proctor:violation", "kind": "phone_detected", "severity": "high"}),
    )
    await _wait_for_call(session.calls, "publish:restore")

    assert any(call.startswith("say:False:") for call in session.calls)
    assert session.calls[-1] == "publish:restore:True:candidate-iv-1"


# --------------------------------------------------------------------------
# Question engine (P10b)
# --------------------------------------------------------------------------

QUIZ_1 = "What is data leakage in one sentence?"
QUIZ_2 = "Precision versus recall — when would you optimise recall?"
QA_1 = "How do you frame a churn problem?"

# Deterministic engine interjection lines (the real ones are random.choice'd
# from sample-reprompt.json; tests pin single lines via monkeypatch).
_DETERMINISTIC_LINES = {
    "reprompt": {"en": ["REPROMPT-LINE"]},
    "skip": {"en": ["SKIP-LINE"]},
}


def _paced_phases():
    return [
        PlanPhase(
            id="ph-intro", kind="intro", title="Opening",
            questions=[PlanQuestion(id="intro-1", text="Tell me about yourself.")],
        ),
        PlanPhase(
            id="ph-quiz", kind="quiz", title="Knowledge checks",
            questions=[
                PlanQuestion(id="quiz-1", text=QUIZ_1),
                PlanQuestion(id="quiz-2", text=QUIZ_2),
            ],
        ),
        PlanPhase(
            id="ph-qa", kind="qa", title="Core competency",
            questions=[PlanQuestion(id="qa-1", text=QA_1)],
        ),
    ]


def _paced_plan() -> InterviewPlan:
    return InterviewPlan(
        interview_brief="b", evaluation_brief="e", assignment_brief="a",
        phases=_paced_phases(),
    )


def _engine_config(**over) -> SessionConfig:
    base = dict(
        interview_id="iv",
        question_engine_enabled=True,
        per_question_silence_sec=2,
    )
    base.update(over)
    return SessionConfig(**base)


def _make_driver(**cfg_over):
    session = _FakeSession()
    closed = asyncio.Event()
    reminding = asyncio.Event()
    now = _FakeNow()
    driver = _build_driver(
        session, _paced_plan(), _engine_config(**cfg_over), closed, reminding,
        now=now,
    )
    assert driver is not None
    return session, driver, closed, reminding, now


def test_build_driver_gates_on_flag_and_paced_questions():
    session = _FakeSession()
    closed = asyncio.Event()
    reminding = asyncio.Event()
    plan_v1 = InterviewPlan(
        interview_brief="b", evaluation_brief="e", assignment_brief="a"
    )
    plan_unpaced = InterviewPlan(
        interview_brief="b", evaluation_brief="e", assignment_brief="a",
        phases=[
            PlanPhase(id="ph-intro", kind="intro", title="Opening",
                      questions=[PlanQuestion(id="i", text="hi")]),
            PlanPhase(id="ph-wrap", kind="wrapup", title="Closing",
                      questions=[PlanQuestion(id="w", text="bye")]),
        ],
    )

    # Flag off → legacy flow even with a v2 plan.
    assert _build_driver(
        session, _paced_plan(),
        SessionConfig(interview_id="iv", question_engine_enabled=False),
        closed, reminding,
    ) is None
    # Flag on but v1 plan (no phases[]) → legacy flow.
    assert _build_driver(
        session, plan_v1, _engine_config(), closed, reminding
    ) is None
    # Flag on but only non-paced kinds (intro/wrapup) → nothing to pace.
    assert _build_driver(
        session, plan_unpaced, _engine_config(), closed, reminding
    ) is None
    # Flag on + paced questions → driver over the paced set.
    driver = _build_driver(
        session, _paced_plan(), _engine_config(), closed, reminding
    )
    assert driver is not None
    assert driver.owns_wait() is True


def test_engine_prompt_variant_gates_on_flag_and_plan():
    plan_v1 = InterviewPlan(
        interview_brief="b", evaluation_brief="e", assignment_brief="a"
    )

    assert "QUESTION ENGINE ACTIVE" in build_system_prompt(
        _paced_plan(), _engine_config()
    )
    assert "QUESTION ENGINE ACTIVE" not in build_system_prompt(
        _paced_plan(), SessionConfig(interview_id="iv", question_engine_enabled=False)
    )
    # v1 plan keeps the legacy prompt even with the flag on.
    assert "QUESTION ENGINE ACTIVE" not in build_system_prompt(
        plan_v1, _engine_config()
    )
    # Vietnamese sessions get the Vietnamese directive.
    assert "QUESTION ENGINE ĐANG BẬT" in build_system_prompt(
        _paced_plan(), _engine_config(language="vi")
    )


async def test_driver_asks_first_question_verbatim_and_broadcasts():
    session, driver, _closed, _reminding, _now = _make_driver()
    room = _FakeRoom(session.calls)
    driver.wire_room(room)

    driver.start()
    await _wait_for_call(session.calls, "say:True:")
    await _wait_for_call(session.calls, "phase:ask:quiz-1")

    assert f"say:True:{QUIZ_1}" in session.calls
    assert driver.owns_wait() is True


async def test_candidate_answer_advances_after_llm_reaction():
    session, driver, _closed, _reminding, _now = _make_driver()
    driver.start()
    await _wait_for_call(session.calls, "say:True:")

    # A real answer advances the engine internally — but the next question
    # waits for the LLM's reaction (no new say yet).
    tags = driver.note_candidate_turn(
        "Leakage means target data sneaking into the features."
    )
    assert tuple(tags) == ("ph-quiz", "quiz-1", "answer")
    assert len([c for c in session.calls if c.startswith("say:")]) == 1

    # The LLM reaction lands (an agent turn) → tagged followup, and only then
    # the next planned question is asked verbatim.
    rtags = driver.note_agent_turn("Nice, that is the right idea.")
    assert tuple(rtags) == ("ph-quiz", "quiz-1", "followup")
    await _wait_for_call(session.calls, f"say:True:{QUIZ_2}")


async def test_silence_reprompts_once_then_skips(monkeypatch):
    import app.agents.interview.agent as agent_module

    monkeypatch.setattr(agent_module, "_REPROMPT_DATA", _DETERMINISTIC_LINES)
    session, driver, _closed, _reminding, now = _make_driver()
    room = _FakeRoom(session.calls)
    driver.wire_room(room)
    driver.start()
    await _wait_for_call(session.calls, "say:True:")

    # Silence past the threshold → the one re-prompt (spoken verbatim).
    now.advance(2.0)
    driver.tick()
    await _wait_for_call(session.calls, "say:True:REPROMPT-LINE")
    assert session.calls.count("say:True:REPROMPT-LINE") == 1

    # Silence continues → skip line + the next question.
    now.advance(2.0)
    driver.tick()
    await _wait_for_call(session.calls, "say:True:SKIP-LINE")
    await _wait_for_call(session.calls, f"say:True:{QUIZ_2}")
    # Broadcasts: reprompted, skipped, then the next ask.
    assert "phase:reprompted:quiz-1" in session.calls
    assert "phase:skipped:quiz-1" in session.calls
    assert "phase:ask:quiz-2" in session.calls


async def test_babble_never_advances_or_resets_the_clock(monkeypatch):
    import app.agents.interview.agent as agent_module

    monkeypatch.setattr(agent_module, "_REPROMPT_DATA", _DETERMINISTIC_LINES)
    session, driver, _closed, _reminding, now = _make_driver()
    driver.start()
    await _wait_for_call(session.calls, "say:True:")

    # Filler-only turns are babble: untagged, engine untouched.
    assert driver.note_candidate_turn("uh") is None
    assert driver.note_candidate_turn("um hm") is None

    # The babble never reset the silence clock → the re-prompt still fires.
    now.advance(2.0)
    driver.tick()
    await _wait_for_call(session.calls, "say:True:REPROMPT-LINE")


async def test_stale_pending_fires_without_reaction():
    # No LLM reaction ever lands (generation failed) → the loop's stale
    # recovery asks the next question anyway; the engine never stalls.
    session = _FakeSession()
    closed = asyncio.Event()
    reminding = asyncio.Event()
    now = _FakeNow()
    engine = QuestionEngine(_paced_phases(), per_question_silence_sec=2, now=now)
    driver = QuestionEngineDriver(
        session, engine, closed, reminding, reaction_timeout=1.0, now=now
    )
    driver.start()
    await _wait_for_call(session.calls, "say:True:")

    driver.note_candidate_turn("A real answer to the first question.")
    assert len([c for c in session.calls if c.startswith("say:")]) == 1

    now.advance(1.5)  # past the reaction timeout
    driver.tick()
    await _wait_for_call(session.calls, f"say:True:{QUIZ_2}")


async def test_exhaustion_from_answer_wraps_up_via_llm():
    # Single paced question: the answer exhausts the engine; after the LLM
    # reaction, the wrap-up is handed to the LLM with the engine instruction.
    session = _FakeSession()
    closed = asyncio.Event()
    reminding = asyncio.Event()
    now = _FakeNow()
    phases = [
        PlanPhase(id="ph-quiz", kind="quiz", title="Knowledge",
                  questions=[PlanQuestion(id="quiz-1", text=QUIZ_1)]),
    ]
    engine = QuestionEngine(phases, per_question_silence_sec=2, now=now)
    driver = QuestionEngineDriver(session, engine, closed, reminding, now=now)

    driver.start()
    await _wait_for_call(session.calls, "say:True:")
    assert driver.note_candidate_turn("A real answer to the only question.")
    driver.note_agent_turn("Thanks, that covers it.")
    await _wait_for_call(session.calls, "generate_reply:none:")

    assert session.calls[-1] == (
        f"generate_reply:none:{WRAP_UP_INSTRUCTIONS['en']}"
    )
    assert driver.owns_wait() is False


async def test_silence_at_last_question_exhausts_with_skip_line(monkeypatch):
    import app.agents.interview.agent as agent_module

    monkeypatch.setattr(agent_module, "_REPROMPT_DATA", _DETERMINISTIC_LINES)
    session = _FakeSession()
    closed = asyncio.Event()
    reminding = asyncio.Event()
    now = _FakeNow()
    phases = [
        PlanPhase(id="ph-quiz", kind="quiz", title="Knowledge",
                  questions=[PlanQuestion(id="quiz-1", text=QUIZ_1)]),
    ]
    engine = QuestionEngine(phases, per_question_silence_sec=2, now=now)
    driver = QuestionEngineDriver(session, engine, closed, reminding, now=now)

    driver.start()
    await _wait_for_call(session.calls, "say:True:")
    now.advance(2.0)
    driver.tick()
    await _wait_for_call(session.calls, "say:True:REPROMPT-LINE")

    # Silence continues at the LAST question → skip line + exhaustion, no
    # further question, then the wrap-up instruction.
    now.advance(2.0)
    driver.tick()
    await _wait_for_call(session.calls, "say:True:SKIP-LINE")
    await _wait_for_call(session.calls, "generate_reply:none:")

    assert session.calls[-1] == (
        f"generate_reply:none:{WRAP_UP_INSTRUCTIONS['en']}"
    )
    assert driver.owns_wait() is False


async def test_proctoring_reminder_pauses_engine(monkeypatch):
    import app.agents.interview.agent as agent_module

    monkeypatch.setattr(agent_module, "_REPROMPT_DATA", _DETERMINISTIC_LINES)
    monkeypatch.setattr(agent_module, "_PROCTOR_REMINDER_COOLDOWN", 0.0)
    session, driver, closed, reminding, now = _make_driver()
    room = _FakeRoom(session.calls)
    ctx = _FakeContext(room)

    _wire_proctoring(
        session, ctx, closed, reminding, _FakeBackend(), "iv-1", "vi", driver
    )
    driver.start()
    await _wait_for_call(session.calls, "say:True:")

    # A high violation mid-wait: the reminder speaks; hold its playout open.
    gate = asyncio.Event()
    session.playout_gate = gate
    room.emit(
        "data_received",
        _Packet({"type": "proctor:violation", "kind": "phone_detected",
                 "severity": "high"}),
    )
    await _wait_for_call(session.calls, "say:False:")

    # While the reminder plays the engine is frozen: fake time keeps running
    # but neither the engine nor tick() may speak.
    now.advance(30.0)
    driver.tick()
    assert len([c for c in session.calls if c.startswith("say:")]) == 2

    # Reminder finishes → engine resumes, but the frozen 30s never counted.
    gate.set()
    await _wait_for_call(session.calls, "publish:restore")
    driver.tick()
    assert len([c for c in session.calls if c.startswith("say:")]) == 2

    # Active silence past the threshold → the re-prompt fires normally.
    now.advance(2.0)
    driver.tick()
    await _wait_for_call(session.calls, "say:True:REPROMPT-LINE")


async def test_switch_mode_pauses_and_resumes_engine(monkeypatch):
    import app.agents.interview.agent as agent_module

    monkeypatch.setattr(agent_module, "_REPROMPT_DATA", _DETERMINISTIC_LINES)
    session, driver, _closed, _reminding, now = _make_driver()
    room = _FakeRoom(session.calls)
    driver.wire_room(room)
    driver.start()
    await _wait_for_call(session.calls, "say:True:")
    assert driver.owns_wait() is True

    # Coding phase: the engine freezes (its questions belong to interview
    # mode); DEAD_AIR ownership is released back to the session.
    room.emit(
        "data_received",
        _Packet({"type": "ui:switch_mode", "mode": "code"}),
    )
    assert driver.owns_wait() is False
    now.advance(30.0)
    driver.tick()
    assert len([c for c in session.calls if c.startswith("say:")]) == 1

    # Back to interview mode: frozen time never counted, cadence resumes.
    room.emit(
        "data_received",
        _Packet({"type": "ui:switch_mode", "mode": "interview"}),
    )
    assert driver.owns_wait() is True
    driver.tick()
    assert len([c for c in session.calls if c.startswith("say:")]) == 1
    now.advance(2.0)
    driver.tick()
    await _wait_for_call(session.calls, "say:True:REPROMPT-LINE")


async def test_engine_turns_tagged_through_transcript_wiring(monkeypatch):
    import app.agents.interview.agent as agent_module

    monkeypatch.setattr(agent_module, "_REPROMPT_DATA", _DETERMINISTIC_LINES)
    session, driver, _closed, _reminding, _now = _make_driver()
    backend = _FakeBackend()
    transcript = TranscriptLog()
    clock = _StubClock(PacingSignal.ON_TRACK)
    _wire_transcript(session, backend, "iv-1", transcript, clock, driver)

    driver.start()
    await _wait_for_call(session.calls, "say:True:")
    # The ask's own conversation item lands (post-playout in real life).
    session.emit("conversation_item_added", _ItemEvent("assistant", QUIZ_1))

    # The candidate answers; the LLM reacts; the next question is asked.
    session.emit(
        "conversation_item_added",
        _ItemEvent("user", "Leakage means target data in the features."),
    )
    session.emit("conversation_item_added", _ItemEvent("assistant", "Good."))
    await _wait_for_call(session.calls, f"say:True:{QUIZ_2}")
    session.emit("conversation_item_added", _ItemEvent("assistant", QUIZ_2))
    await asyncio.sleep(0.05)  # drain the incremental flush tasks

    assert [(t.role, t.kind, t.question_id) for t in transcript.turns()] == [
        ("agent", "ask", "quiz-1"),
        ("candidate", "answer", "quiz-1"),
        ("agent", "followup", "quiz-1"),
        ("agent", "ask", "quiz-2"),
    ]
    # The flushed wire bodies carry the tags additively.
    assert [b["kind"] for b in backend.appended] == [
        "ask", "answer", "followup", "ask",
    ]
    assert [b["question_id"] for b in backend.appended] == [
        "quiz-1", "quiz-1", "quiz-1", "quiz-2",
    ]


async def test_finalized_turns_publish_ui_transcript(monkeypatch):
    """P11: every finalized turn reaches the room as ui:transcript, final and
    tagged when the engine drives the turn (works with the flag off too)."""
    import app.agents.interview.agent as agent_module

    monkeypatch.setattr(agent_module, "_REPROMPT_DATA", _DETERMINISTIC_LINES)
    session, driver, _closed, _reminding, _now = _make_driver()
    room = _FakeRoom(session.calls)
    backend = _FakeBackend()
    transcript = TranscriptLog()
    clock = _StubClock(PacingSignal.ON_TRACK)
    _wire_transcript(session, backend, "iv-1", transcript, clock, driver, room)

    driver.start()
    await _wait_for_call(session.calls, "say:True:")
    session.emit("conversation_item_added", _ItemEvent("assistant", QUIZ_1))
    session.emit(
        "conversation_item_added",
        _ItemEvent("user", "Leakage means target data in the features."),
    )
    await asyncio.sleep(0.05)  # drain the publish + flush tasks

    transcripts = [m for m in room.published if m["type"] == "ui:transcript"]
    assert len(transcripts) == 2
    assert transcripts[0]["role"] == "agent"
    assert transcripts[0]["text"] == QUIZ_1
    assert transcripts[0]["final"] is True
    assert transcripts[0]["question_id"] == "quiz-1"
    assert transcripts[0]["phase_id"] == "ph-quiz"
    assert transcripts[1]["role"] == "candidate"
    assert transcripts[1]["final"] is True
    assert transcripts[1]["question_id"] == "quiz-1"
    # The publish and the backend flush carry the same ts (dedupe key).
    assert transcripts[1]["ts"] == backend.appended[1]["ts"]


async def test_flag_off_turns_still_publish_ui_transcript():
    """ui:transcript is not gated on the engine flag: legacy sessions stream
    the transcript too (untagged)."""
    session = _FakeSession()
    room = _FakeRoom(session.calls)
    backend = _FakeBackend()
    _wire_transcript(
        session, backend, "iv-1", TranscriptLog(), _StubClock(PacingSignal.ON_TRACK),
        None, room,
    )

    session.emit("conversation_item_added", _ItemEvent("assistant", "Welcome."))
    session.emit("conversation_item_added", _ItemEvent("user", "Hi, ready."))
    await asyncio.sleep(0.05)

    transcripts = [m for m in room.published if m["type"] == "ui:transcript"]
    assert [(m["role"], m["text"], m["final"]) for m in transcripts] == [
        ("agent", "Welcome.", True),
        ("candidate", "Hi, ready.", True),
    ]
    assert all("question_id" not in m and "phase_id" not in m for m in transcripts)


class _FakeModuleTime:
    """Pins the agent module's ``time.monotonic`` (the throttle window) while
    every other attribute — ``time.time()`` for the ts field — delegates to
    the real module. Starts above the window so the first interim clears the
    ``0.0`` sentinel."""

    def __init__(self) -> None:
        self.monotonic_now = 100.0

    def monotonic(self) -> float:
        return self.monotonic_now

    def __getattr__(self, name: str):  # noqa: ANN202
        return getattr(time, name)


async def test_interim_transcribed_publishes_throttled(monkeypatch):
    """P11: interim STT hypotheses stream to the room as final:false, at most
    one per ``_UI_INTERIM_MIN_INTERVAL`` — and the throttle RELEASES once the
    window elapses. Finals never take this path."""
    import app.agents.interview.agent as agent_module

    session = _FakeSession()
    room = _FakeRoom(session.calls)
    backend = _FakeBackend()
    _wire_transcript(
        session, backend, "iv-1", TranscriptLog(),
        _StubClock(PacingSignal.ON_TRACK), None, room,
    )

    fake_time = _FakeModuleTime()
    monkeypatch.setattr(agent_module, "time", fake_time)

    def _interim(text: str, *, final: bool = False) -> None:
        session.emit(
            "user_input_transcribed",
            SimpleNamespace(transcript=text, is_final=final),
        )

    _interim("Leakage means")  # t=100.0 → first publish clears the sentinel
    fake_time.monotonic_now = 100.2
    _interim("Leakage means target data")  # 0.2s later → throttled away
    fake_time.monotonic_now = 100.7
    # 0.7s since the last publish → the window elapsed, the throttle releases
    _interim("Leakage means target data in features.")
    _interim("Final text.", final=True)
    await asyncio.sleep(0.05)

    transcripts = [m for m in room.published if m["type"] == "ui:transcript"]
    assert [(m["role"], m["text"], m["final"]) for m in transcripts] == [
        ("candidate", "Leakage means", False),
        ("candidate", "Leakage means target data in features.", False),
    ]
    # The final never arrives via this path (conversation_item_added owns it)
    # and nothing was persisted for the interim.
    assert not any(m["final"] for m in transcripts)
    assert backend.appended == []


async def test_flag_off_transcript_stays_untagged():
    # driver=None (flag off): turns flow exactly as before — no engine says,
    # no broadcasts, no tags on turns or flush bodies.
    session = _FakeSession()
    room = _FakeRoom(session.calls)
    backend = _FakeBackend()
    transcript = TranscriptLog()
    clock = _StubClock(PacingSignal.ON_TRACK)

    _wire_transcript(session, backend, "iv-1", transcript, clock)
    assert _build_driver(
        session, _paced_plan(),
        SessionConfig(interview_id="iv", question_engine_enabled=False),
        asyncio.Event(), asyncio.Event(),
    ) is None

    session.emit("conversation_item_added", _ItemEvent("assistant", "Welcome."))
    session.emit("conversation_item_added", _ItemEvent("user", "Hi, ready."))
    await asyncio.sleep(0.05)

    assert [(t.role, t.content) for t in transcript.turns()] == [
        ("agent", "Welcome."), ("candidate", "Hi, ready."),
    ]
    assert all(
        t.phase_id is None and t.question_id is None and t.kind is None
        for t in transcript.turns()
    )
    assert [b["kind"] for b in backend.appended] == [None, None]
    assert not any(c.startswith("phase:") for c in session.calls)


async def test_run_pacing_suppresses_dead_air_while_engine_owns_wait():
    session = _FakeSession()
    clock = _StubClock(PacingSignal.DEAD_AIR)
    closed = asyncio.Event()
    driver = SimpleNamespace(tick=lambda: None, owns_wait=lambda: True)

    task = asyncio.create_task(
        _run_pacing(session, clock, closed, asyncio.Event(), driver)
    )
    await asyncio.sleep(2.3)  # at least two 1s ticks
    closed.set()
    await asyncio.wait_for(task, timeout=1.0)

    assert not any(c.startswith("generate_reply:") for c in session.calls)


async def test_run_pacing_dead_air_nudges_once_engine_released():
    session = _FakeSession()
    clock = _StubClock(PacingSignal.DEAD_AIR)
    closed = asyncio.Event()
    driver = SimpleNamespace(tick=lambda: None, owns_wait=lambda: False)

    task = asyncio.create_task(
        _run_pacing(session, clock, closed, asyncio.Event(), driver)
    )
    await asyncio.sleep(1.35)  # one 1s tick
    closed.set()
    await asyncio.wait_for(task, timeout=1.0)

    assert any(
        c.startswith("generate_reply:none:The candidate has gone quiet")
        for c in session.calls
    )
