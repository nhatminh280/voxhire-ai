"""Generation inside the per-turn budget (no network)."""

import json

import httpx
import pytest
from pydantic import BaseModel

from app.agents.interview_core.agent import LiveInterview
from app.agents.interview_core.generate import GenerationFailed, TurnBudget, generate
from app.llm.budget import Budget
from app.llm.client import LlmClient
from app.llm.errors import LlmBudgetExceeded, LlmTransportError
from app.llm.settings import AgentLlmSettings, LlmSettings, Price
from app.orchestrator.config import InterviewRules
from test.orchestrator.llm_fakes import fake_http, sse_chunks, sse_response

AGENTS = ("interview", "interview", "interview_fallback")
USAGE = {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120}
GOOD = '{"text": "Bạn đặt index trên cột nào?"}'
MESSAGES = [{"role": "user", "content": "Ngữ cảnh"}]


class Out(BaseModel):
    text: str


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


def make_client(handler, budget_usd=5.0):
    def agent(model):
        return AgentLlmSettings(
            base_url="https://a.example.test/v1",
            api_key_env="TEST_KEY",
            model=model,
            max_tokens=100,
        )

    settings = LlmSettings(
        agents={
            "interview": agent("google/gemma"),
            "interview_fallback": agent("minimax/minimax-m3"),
        },
        prices={
            "google/gemma": Price(input_per_m=0.2, output_per_m=0.4),
            "minimax/minimax-m3": Price(input_per_m=0.2, output_per_m=0.4),
        },
        budget_usd=budget_usd,
    )
    return LlmClient(
        settings,
        Budget(budget_usd),
        http_client=fake_http(handler),
        env={"TEST_KEY": "k"},
    )


def scripted(plan):
    """Handler answering per call index: text -> ok, None -> HTTP 500."""
    seen = []

    def handler(request):
        model = json.loads(request.content)["model"]
        seen.append(model)
        step = plan[min(len(seen) - 1, len(plan) - 1)]
        if step is None:
            return httpx.Response(500, json={"error": "boom"})
        return sse_response(sse_chunks([step], USAGE))

    handler.seen = seen
    return handler


def run(handler, budget=None, **kw):
    budget = budget or TurnBudget(InterviewRules(), Clock())
    client = make_client(handler, **kw)
    return generate(client, AGENTS, MESSAGES, Out, "iv1", budget), budget


def test_first_attempt_succeeds():
    handler = scripted([GOOD])
    result, budget = run(handler)
    assert result.answer.text.startswith("Bạn đặt index")
    assert result.errors == []
    assert len(result.call_ids) == 1
    assert result.call_ids[0] == result.record.call_id
    assert result.latency_s == result.record.total_s
    assert handler.seen == ["google/gemma"]
    assert budget.generation_left() == 2


def test_two_failures_then_fallback_model_answers():
    handler = scripted([None, "không phải json", GOOD])
    result, budget = run(handler)
    assert result.record.model == "minimax/minimax-m3"
    assert handler.seen == [
        "google/gemma", "google/gemma", "minimax/minimax-m3"
    ]
    assert len(result.errors) == 2
    assert result.errors[0].startswith("LlmTransportError: ")
    assert result.errors[1].startswith("LlmOutputError: ")
    assert len(result.call_ids) == 3
    assert budget.generation_left() == 0
    assert result.latency_s > 0


def test_stops_at_three_calls():
    handler = scripted([None])
    budget = TurnBudget(InterviewRules(), Clock())
    client = make_client(handler)
    with pytest.raises(GenerationFailed) as info:
        generate(client, AGENTS, MESSAGES, Out, "iv1", budget)
    assert len(handler.seen) == 3
    assert len(info.value.errors) == 3
    assert len(info.value.call_ids) == 3


def test_shared_budget_with_regeneration():
    handler = scripted([GOOD])
    budget = TurnBudget(InterviewRules(), Clock())
    budget.spend_generation()
    budget.spend_generation()
    result, _ = run(handler, budget)
    assert handler.seen == ["minimax/minimax-m3"]
    assert result.record.model == "minimax/minimax-m3"
    assert budget.generation_left() == 0


def test_turn_deadline_stops_retries():
    clock = Clock()

    def handler(request):
        clock.now += 16.0
        return httpx.Response(500, json={"error": "slow"})

    seen = []
    budget = TurnBudget(InterviewRules(), clock)
    client = make_client(lambda r: (seen.append(1), handler(r))[1])
    with pytest.raises(GenerationFailed) as info:
        generate(client, AGENTS, MESSAGES, Out, "iv1", budget)
    assert len(seen) == 1
    assert len(info.value.call_ids) == 1
    assert budget.time_left() <= 0


def test_budget_exceeded_is_not_retried():
    handler = scripted([GOOD])
    budget = TurnBudget(InterviewRules(), Clock())
    client = make_client(handler, budget_usd=0.0)
    with pytest.raises(LlmBudgetExceeded):
        generate(client, AGENTS, MESSAGES, Out, "iv1", budget)
    assert handler.seen == []


def test_no_attempt_when_window_is_too_short():
    clock = Clock()
    handler = scripted([GOOD])
    budget = TurnBudget(InterviewRules(), clock)
    clock.now = 12.0  # 3 s left: less than MIN_CALL_WINDOW_S
    client = make_client(handler)
    with pytest.raises(GenerationFailed) as info:
        generate(client, AGENTS, MESSAGES, Out, "iv1", budget)
    assert handler.seen == []
    assert info.value.latency_s == 0.0


def test_failed_attempts_latency_is_reported():
    handler = scripted([None])
    budget = TurnBudget(InterviewRules(), Clock())
    client = make_client(handler)
    with pytest.raises(GenerationFailed) as info:
        generate(client, AGENTS, MESSAGES, Out, "iv1", budget)
    assert info.value.latency_s > 0


PINNED = {"order": ["friendli", "coreweave"], "allow_fallbacks": True}


class _Stall(httpx.SyncByteStream):
    """A stream that names its provider in a contentless chunk, then times out."""

    def __init__(self, provider):
        self._provider = provider

    def __iter__(self):
        head = {"id": "x", "object": "chat.completion.chunk", "created": 0, "model": "m",
                "provider": self._provider,
                "choices": [{"index": 0, "delta": {"role": "assistant"}, "finish_reason": None}]}
        yield f"data: {json.dumps(head)}\n\n".encode()
        raise httpx.ReadTimeout("silent")


def routed(plan, clock=None, step_s=0.0):
    """Handler per call index: ("ok"|"bad", provider), ("stall", provider|None) or "http500".
    Records each request's model and `provider` routing (None when absent)."""
    seen = []

    def handler(request):
        body = json.loads(request.content)
        seen.append((body["model"], body.get("provider")))
        if clock is not None:
            clock.now += step_s
        step = plan[min(len(seen) - 1, len(plan) - 1)]
        if step == "http500":
            return httpx.Response(500, json={"error": "boom"})
        kind, provider = step
        if kind == "stall":
            if provider is None:  # no response at all: nothing names the provider
                raise httpx.ReadTimeout("no headers", request=request)
            return httpx.Response(200, stream=_Stall(provider),
                                  headers={"content-type": "text/event-stream"})
        text = GOOD if kind == "ok" else "không phải json"
        return sse_response(sse_chunks([text], USAGE, provider=provider))

    handler.seen = seen
    return handler


def make_pinned_client(handler):
    def agent(model, extra):
        return AgentLlmSettings(base_url="https://openrouter.ai/api/v1", api_key_env="TEST_KEY", model=model,
                                max_tokens=100, timeout_s=10, first_token_timeout_s=4, extra_body=extra)

    settings = LlmSettings(
        agents={"interview": agent("google/gemma", {"provider": PINNED, "reasoning": {"enabled": False}}),
                "interview_fallback": agent("minimax/minimax-m3", {"reasoning": {"enabled": False}})},
        prices={"google/gemma": Price(input_per_m=0.2, output_per_m=0.4),
                "minimax/minimax-m3": Price(input_per_m=0.2, output_per_m=0.4)},
    )
    return LlmClient(settings, Budget(5.0), http_client=fake_http(handler), env={"TEST_KEY": "k"})


def run_pinned(handler, budget=None, agents=AGENTS):
    budget = budget or TurnBudget(InterviewRules(), Clock())
    return generate(make_pinned_client(handler), agents, MESSAGES, Out, "iv1", budget)


def test_retry_after_first_token_timeout_rotates_provider_order():
    handler = routed([("stall", None), ("ok", "CoreWeave")])
    result = run_pinned(handler)
    assert result.record.provider == "CoreWeave"
    assert result.errors[0].startswith("LlmTimeout: ")
    assert handler.seen == [
        ("google/gemma", PINNED),
        ("google/gemma", {"order": ["coreweave", "friendli"], "allow_fallbacks": True}),
    ]


def test_retry_ignores_known_stalled_provider():
    handler = routed([("stall", "Friendli"), ("ok", "CoreWeave")])
    result = run_pinned(handler)
    assert result.record.provider == "CoreWeave"
    assert handler.seen[1] == (
        "google/gemma", {"order": ["coreweave", "friendli"], "allow_fallbacks": True, "ignore": ["friendli"]})


def test_retry_after_transport_error_rotates_provider_order():
    handler = routed(["http500", ("ok", "CoreWeave")])
    run_pinned(handler)
    assert handler.seen[1] == ("google/gemma", {"order": ["coreweave", "friendli"], "allow_fallbacks": True})


def test_output_error_retry_keeps_provider_order():
    handler = routed([("bad", "Friendli"), ("ok", "Friendli")])
    result = run_pinned(handler)
    assert result.errors[0].startswith("LlmOutputError: ")
    assert handler.seen == [("google/gemma", PINNED), ("google/gemma", PINNED)]


def test_second_stall_of_the_same_agent_rotates_again_and_ignores_both():
    handler = routed([("stall", "Friendli"), ("stall", "CoreWeave"), ("ok", "DeepInfra")])
    run_pinned(handler, agents=("interview",) * 3)
    assert handler.seen[2] == (
        "google/gemma", {"order": ["friendli", "coreweave"], "allow_fallbacks": True,
                         "ignore": ["friendli", "coreweave"]})


def test_stalled_provider_outside_the_pinned_order_is_not_ignored():
    # OpenRouter fell back to a provider outside the order; its display name is no slug to send back.
    handler = routed([("stall", "DeepInfra"), ("ok", "CoreWeave")])
    run_pinned(handler)
    assert handler.seen[1] == ("google/gemma", {"order": ["coreweave", "friendli"], "allow_fallbacks": True})


def test_fallback_agent_without_provider_is_unchanged():
    handler = routed([("stall", "Friendli"), ("stall", None), ("ok", None)])
    result = run_pinned(handler)
    assert result.record.model == "minimax/minimax-m3"
    assert result.record.provider is None
    assert handler.seen[2] == ("minimax/minimax-m3", None)


def test_turn_budget_still_bounds_retries():
    clock = Clock()
    handler = routed([("stall", "Friendli")], clock=clock, step_s=6.0)
    budget = TurnBudget(InterviewRules(), clock)
    with pytest.raises(GenerationFailed) as info:
        run_pinned(handler, budget)
    # 6 s + 6 s spent: 3 s left < MIN_CALL_WINDOW_S, so the fallback never runs
    assert [model for model, _ in handler.seen] == ["google/gemma", "google/gemma"]
    assert handler.seen[1][1]["ignore"] == ["friendli"]
    assert len(info.value.call_ids) == 2
    assert budget.generation_left() == 1


def _timeout_seen(seen):
    """Handler that records the HTTP read timeout of each request."""

    def handler(request):
        seen.append(request.extensions["timeout"]["read"])
        return sse_response(sse_chunks([GOOD], USAGE))

    return handler


def test_each_call_capped_by_time_left():
    clock = Clock()
    seen = []
    budget = TurnBudget(InterviewRules(), clock)
    clock.now = 9.0  # 6 s left of the 15 s turn; the agent's own timeout is 30 s
    generate(make_client(_timeout_seen(seen)), AGENTS, MESSAGES, Out, "iv1", budget)
    assert len(seen) == 1
    assert 0 < seen[0] <= 6.0


def test_generate_passes_time_left_to_the_client():
    clock = Clock()
    got = []

    class Spy:
        def call_with_record(self, agent, messages, result_type, **kw):
            got.append(kw["timeout_s"])
            raise LlmTransportError("down")

    budget = TurnBudget(InterviewRules(), clock)
    clock.now = 9.0
    with pytest.raises(GenerationFailed):
        generate(Spy(), AGENTS, MESSAGES, Out, "iv1", budget)
    assert got == [pytest.approx(6.0)] * 3  # the frozen clock allows all three attempts


def _live_with_guard(handler, clock):
    cfg = AgentLlmSettings(base_url="https://a.example.test/v1", api_key_env="TEST_KEY",
                           model="m", max_tokens=100)
    settings = LlmSettings(agents={"guard": cfg},
                           prices={"m": Price(input_per_m=0.2, output_per_m=0.4)})
    client = LlmClient(settings, Budget(5.0), http_client=fake_http(handler),
                       env={"TEST_KEY": "k"})
    return LiveInterview(client, InterviewRules(), clock)


def _run_guard_at(clock, now, seen):
    def handler(request):
        seen.append(request.extensions["timeout"]["read"])
        return sse_response(sse_chunks(['{"ok": true}'], USAGE))

    live = _live_with_guard(handler, clock)
    budget = TurnBudget(InterviewRules(), clock)
    clock.now = now
    return live._guard("Bạn đặt index trên cột nào?", "dig", ("dig",), [], "Ngữ cảnh", budget, "iv1")


def test_guard_call_capped_by_time_left():
    seen = []
    out = _run_guard_at(Clock(), 9.0, seen)  # 6 s left
    assert out.called_llm is True
    assert len(seen) == 1 and 0 < seen[0] <= 6.0


def test_guard_skipped_when_too_little_time():
    seen = []
    out = _run_guard_at(Clock(), 12.0, seen)  # 3 s left: below MIN_CALL_WINDOW_S
    assert seen == []
    assert out.called_llm is False
    assert out.ok is True  # the hard rules alone passed it
