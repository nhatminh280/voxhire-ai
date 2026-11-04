"""The inspector's tool loop on a scripted chat client (P13).

A fake ``SupportsChatGetResponse`` client pops one scripted ``ChatResponse``
per ``get_response`` call — the agent loop calls once per model turn, and the
scripted function calls drive the REAL inspector tools (stateful closures).
This proves the loop, the new coverage tool, the plain-text retry (the
2-attempt loop) and the glm thinking-trap signature with ZERO network.
"""

import logging

import pytest
from agent_framework import ChatResponse, Content, FunctionInvocationLayer, Message

import app.agents.inspector.agent as inspector_agent
from app.agents.inspector.agent import run_inspector_agent
from app.schemas.evaluation import EvaluationRequest


# ── the scripted client ──────────────────────────────────────────────────────


class _ScriptedRawClient:
    """The raw layer of the fake: pops one scripted response per model turn.

    The agent loop (well — the function-invocation layer) calls the raw
    client once per model turn, so ``turns_seen`` counts turns across BOTH
    retry attempts."""

    additional_properties: dict = {}

    def get_response(self, messages, *, stream=False, **_kwargs):
        assert stream is False, "the inspector loop runs non-streaming"
        self.turns_seen += 1
        response = self._responses.pop(0)

        async def _ret():
            return response

        return _ret()


class ScriptedChatClient(FunctionInvocationLayer, _ScriptedRawClient):
    """A chat client the agent loop can actually drive: the SAME mixin
    composition as ``OpenAIChatCompletionClient`` (the function-invocation
    layer sits in the client stack, not in Agent), over a raw base that
    serves the scripted responses. The layer executes the scripted tool
    calls against the REAL inspector tools and loops — zero network."""

    def __init__(self, responses: list[ChatResponse]):
        super().__init__()  # FunctionInvocationLayer state (raw base has none)
        self._responses = list(responses)
        self.turns_seen = 0


def _tool_call(tool_name: str, **args) -> ChatResponse:
    """One scripted model turn: a single tool call (the loop keeps going)."""
    return ChatResponse(
        messages=[
            Message(
                role="assistant",
                contents=[
                    Content.from_function_call(
                        call_id=f"call-{tool_name}", name=tool_name, arguments=args
                    )
                ],
            )
        ],
        finish_reason="tool_calls",
    )


class _RawGlmMessage:
    """The raw provider message the glm fallback pins on its copied text:
    ``content`` empty, ``reasoning_content`` populated (the thinking trap)."""

    content = None
    reasoning_content = "Let me think about how to score this candidate..."


def _text_turn(text: str, raw_message: object | None = None) -> ChatResponse:
    """One scripted model turn: plain text — ends the loop (the plain-text
    failure mode the retry exists for). ``raw_message`` simulates the glm
    reasoning fallback having produced this text from reasoning."""
    content = (
        Content.from_text(text=text, raw_representation=raw_message)
        if raw_message is not None
        else Content.from_text(text=text)
    )
    return ChatResponse(messages=[Message(role="assistant", contents=[content])])


# ── the request under evaluation ─────────────────────────────────────────────


def _req() -> EvaluationRequest:
    """A v2-plan request: 3 paced qa questions — qa-1 asked+answered,
    qa-2 skipped by silence, qa-3 skipped by HR (the P12 tag)."""
    return EvaluationRequest(
        interview_id="iv-loop-1",
        candidate_name="Nguyen Loop Test",
        position="Backend Engineer",
        language="en",
        evaluation_brief=(
            "Score: Core engineering 0.5, Communication 0.3, Problem solving 0.2."
        ),
        transcript=[
            {"role": "agent", "content": "Welcome!"},
            {
                "role": "agent",
                "content": "How do you find duplicates?",
                "kind": "ask",
                "question_id": "qa-1",
            },
            {
                "role": "candidate",
                "content": "I would use a hash map for O(n).",
                "kind": "answer",
                "question_id": "qa-1",
            },
            {
                "role": "agent",
                "content": "Let's move on.",
                "kind": "skip",
                "question_id": "qa-2",
                "by": "engine",
            },
            {
                "role": "agent",
                "content": "Moving on per HR.",
                "kind": "skip",
                "question_id": "qa-3",
                "by": "hr",
            },
        ],
        phases=[
            {"id": "phase-1", "kind": "intro", "title": "Intro", "questions": []},
            {
                "id": "phase-2",
                "kind": "qa",
                "title": "Q&A",
                "questions": [
                    {"id": "qa-1", "text": "How do you find duplicates?"},
                    {"id": "qa-2", "text": "Explain CAP theorem."},
                    {"id": "qa-3", "text": "Design a rate limiter."},
                ],
            },
        ],
    )


def _full_script() -> list[ChatResponse]:
    """The happy-path script: workflow tools → 3 scores → finalize → report.

    A FACTORY, not a module-level list: the invocation layer mutates the
    scripted responses while looping (function results merge into them in
    place), so shared objects would be spent after the first test."""
    return [
        _tool_call("get_evaluation_brief"),
        _tool_call("get_coverage_report"),
        _tool_call("get_candidate_context"),
        _tool_call("search_transcript", query="hash", max_results=3),
        _tool_call(
            "score_competency",
            name="Core engineering",
            score=4.0,
            weight=0.5,
            rationale="Correct O(n) duplicate answer.",
            evidence="I would use a hash map",
        ),
        _tool_call(
            "score_competency",
            name="Communication",
            score=3.0,
            weight=0.3,
            rationale="Clear but terse.",
        ),
        _tool_call(
            "score_competency",
            name="Problem solving",
            score=3.5,
            weight=0.2,
            rationale="Methodical.",
        ),
        _tool_call(
            "finalize_scorecard",
            headline="Solid fundamentals, two questions skipped.",
            summary="Answered the first question well. CAP theorem and the rate"
            " limiter design were never answered — one silence skip, one HR skip.",
            recommendation="lean_hire",
            strengths=["Clear algorithmic answer."],
            concerns=["Two of three planned questions not delivered."],
            red_flags=[],
            next_steps="Re-probe system design in a follow-up round.",
        ),
        _tool_call("generate_report"),
        _text_turn("Done — the report is generated."),
    ]


def _install_script(monkeypatch, responses) -> ScriptedChatClient:
    client = ScriptedChatClient(responses)
    monkeypatch.setattr(inspector_agent, "get_chat_client", lambda _p: client)
    monkeypatch.setattr(inspector_agent, "get_chat_options", lambda _p: {})
    return client


# ── the loop ─────────────────────────────────────────────────────────────────


async def test_full_tool_loop_produces_report(monkeypatch):
    """The scripted tool calls drive the REAL tools end to end: the loop
    walks the workflow, finalize_scorecard locks the ScoreCard, and
    generate_report builds the actual PDF + markdown."""
    client = _install_script(monkeypatch, _full_script())

    out = await run_inspector_agent(_req())

    assert client.turns_seen == len(_full_script())  # one turn per scripted step
    assert out.source == "inspector-agent"
    assert out.report["is_mock"] is False
    assert out.report["candidate_name"] == "Nguyen Loop Test"  # _backfill
    assert len(out.report["competencies"]) == 3
    assert out.report["overall_score"] == 3.6  # weighted: (4*.5+3*.3+3.5*.2)/1.0
    assert out.pdf_base64  # generate_report tool ran (real bytes)
    assert "Question Coverage" in out.report_markdown


async def test_loop_report_carries_deterministic_coverage(monkeypatch):
    """The report dict attaches the coverage rollup computed from the plan
    + transcript tags — not from anything the model said."""
    _install_script(monkeypatch, _full_script())

    out = await run_inspector_agent(_req())

    assert out.report["coverage"] == {
        "planned": 3,
        "asked": 1,
        "skipped_silence": 1,
        "skipped_hr": 1,
        "skipped_questions": [
            {"question_id": "qa-2", "text": "Explain CAP theorem.", "by": "engine"},
            {"question_id": "qa-3", "text": "Design a rate limiter.", "by": "hr"},
        ],
        "unaccounted": 0,  # union: every planned id is tagged ask-or-skip
    }


async def test_loop_without_phases_has_no_coverage(monkeypatch):
    """Old payloads (no phases): no coverage key in the report, no section
    in the markdown — the without-phases contract stays byte-stable."""
    _install_script(monkeypatch, _full_script())

    req = _req().model_copy(update={"phases": None})
    out = await run_inspector_agent(req)

    assert "coverage" not in out.report
    assert "Question Coverage" not in out.report_markdown


async def test_plain_text_attempt_retries_with_firmer_prompt(monkeypatch, caplog):
    """The ac76344 retry: an attempt that answers in plain text (no
    finalize_scorecard) logs the failure and the SECOND attempt — same fake
    client, firmer prompt — runs the full workflow and succeeds."""
    script = [
        _tool_call("get_evaluation_brief"),
        _text_turn("I would score this candidate 4/5 overall. They did well."),
        *_full_script(),
    ]
    client = _install_script(monkeypatch, script)

    with caplog.at_level(logging.WARNING, logger="app.agents.inspector.agent"):
        out = await run_inspector_agent(_req())

    # attempt 1 consumed 2 turns, attempt 2 consumed the full script
    assert client.turns_seen == 2 + len(_full_script())
    assert "attempt 1 ended without finalize_scorecard()" in caplog.text
    assert "attempt 2" not in caplog.text  # the retry succeeded
    assert out.report["overall_score"] == 3.6


async def test_plain_text_attempt_signature_is_not_the_thinking_trap(
    monkeypatch, caplog
):
    """A genuine plain-text answer (text the model actually wrote) has NO
    trap signature — the warning stays plain, no false 'glm thinking trap'."""
    script = [
        _tool_call("get_evaluation_brief"),
        _text_turn("Plain answer, no tools called."),
        *_full_script(),
    ]
    _install_script(monkeypatch, script)

    with caplog.at_level(logging.WARNING, logger="app.agents.inspector.agent"):
        await run_inspector_agent(_req())

    assert "attempt 1 ended without finalize_scorecard()" in caplog.text
    assert "glm thinking trap" not in caplog.text
    assert "final turn:" not in caplog.text


async def test_thinking_trap_signature_logged(monkeypatch, caplog):
    """The glm thinking trap signature: the final turn's text exists ONLY
    because the reasoning fallback copied it (raw message shows content
    empty + reasoning_content present) — the distinct signature is logged
    for the provider profile."""
    trap_text = _RawGlmMessage.reasoning_content
    script = [
        _tool_call("get_evaluation_brief"),
        _text_turn(trap_text, raw_message=_RawGlmMessage()),
        *_full_script(),
    ]
    _install_script(monkeypatch, script)

    with caplog.at_level(logging.WARNING, logger="app.agents.inspector.agent"):
        out = await run_inspector_agent(_req())

    assert "glm thinking trap" in caplog.text
    assert "reasoning-only final turn" in caplog.text
    assert out.report["overall_score"] == 3.6  # the retry still recovered


async def test_empty_final_turn_signature_logged(monkeypatch, caplog):
    """A final turn with no text and no tool calls gets its own signature
    (distinct from the reasoning-only trap)."""
    script = [
        _tool_call("get_evaluation_brief"),
        ChatResponse(messages=[Message(role="assistant", contents=[])]),
        *_full_script(),
    ]
    _install_script(monkeypatch, script)

    with caplog.at_level(logging.WARNING, logger="app.agents.inspector.agent"):
        await run_inspector_agent(_req())

    assert "empty final turn" in caplog.text
    assert "glm thinking trap" not in caplog.text


async def test_both_attempts_fail_raises(monkeypatch, caplog):
    """Two plain-text attempts exhaust the retry → ValueError (the router
    turns it into a 500; the backend keeps the interview EVALUATING)."""
    script = [
        _tool_call("get_evaluation_brief"),
        _text_turn("Answer in prose, attempt one."),
        _tool_call("get_evaluation_brief"),
        _text_turn("Answer in prose, attempt two."),
    ]
    _install_script(monkeypatch, script)

    with caplog.at_level(logging.WARNING, logger="app.agents.inspector.agent"):
        with pytest.raises(ValueError, match="finalize_scorecard"):
            await run_inspector_agent(_req())

    assert "attempt 1 ended without" in caplog.text
    assert "attempt 2 ended without" in caplog.text
