"""Metered OpenRouter chat client of the Inspector: budget + call log, no network."""

import json
from typing import Any

import httpx
import pytest

from app.agents.inspector.domain.metered_client import (
    _MeteringTransport,
    build_metered_chat_client,
    metered_chat_options,
)
from app.contracts import LlmCallLog
from app.llm.budget import Budget, estimate_input_tokens, worst_case_usd
from app.llm.errors import LlmBudgetExceeded, LlmConfigError, LlmError
from app.llm.settings import AgentLlmSettings, LlmSettings, Price

KEY_ENV = "INSPECTOR_TEST_KEY"
MODEL = "test/inspector-model"
PRICE = Price(input_per_m=0.20, output_per_m=0.40)
MAX_TOKENS = 256
USER_TEXT = "Chấm điểm ứng viên này."


class _ListLogger:
    """Collects the call records in memory."""

    def __init__(self) -> None:
        self.items: list[LlmCallLog] = []

    def write(self, entry: LlmCallLog) -> None:
        self.items.append(entry)


def _settings(base_url: str = "https://openrouter.ai/api/v1") -> LlmSettings:
    agent = AgentLlmSettings(
        base_url=base_url,
        api_key_env=KEY_ENV,
        model=MODEL,
        max_tokens=MAX_TOKENS,
        extra_body={"reasoning": {"enabled": False}},
    )
    return LlmSettings(
        agents={"inspector": agent}, prices={MODEL: PRICE}, budget_usd=1.0
    )


def _completion(usage: dict[str, Any] | None) -> dict[str, Any]:
    body: dict[str, Any] = {
        "id": "x",
        "object": "chat.completion",
        "created": 0,
        "model": MODEL,
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": "ok"},
                "finish_reason": "stop",
            }
        ],
    }
    if usage is not None:
        body["usage"] = usage
    return body


class _Inner:
    """Scripted inner transport that counts the requests it receives."""

    def __init__(self, response: httpx.Response) -> None:
        self.calls = 0
        self.bodies: list[dict[str, Any]] = []
        self.transport = httpx.MockTransport(self._handle)
        self._response = response

    def _handle(self, request: httpx.Request) -> httpx.Response:
        self.calls += 1
        self.bodies.append(json.loads(request.content))
        return self._response


def _ok(usage: dict[str, Any] | None) -> _Inner:
    return _Inner(httpx.Response(200, json=_completion(usage)))


def _build(inner: _Inner, budget: Budget, logger: _ListLogger):
    return build_metered_chat_client(
        _settings(),
        budget,
        logger,
        "iv-1",
        env={KEY_ENV: "sk-test-secret"},
        inner=inner.transport,
    )


async def _chat_once(client) -> Any:
    """One non-streaming call through agent_framework's ``get_response``.

    The framework wraps every transport error in ``ChatClientException``; the
    cause (e.g. ``LlmBudgetExceeded``) is its ``__cause__``, unwrapped here.
    """
    from agent_framework import Message
    from agent_framework.exceptions import ChatClientException

    try:
        return await client.get_response(
            [Message("user", [USER_TEXT])],
            options=metered_chat_options(_settings()),
        )
    except ChatClientException as exc:
        if isinstance(exc.__cause__, LlmError):
            raise exc.__cause__ from exc
        raise


def _worst() -> float:
    messages = [{"role": "user", "content": USER_TEXT}]
    return worst_case_usd(PRICE, estimate_input_tokens(messages), MAX_TOKENS)


async def test_provider_cost_is_settled_and_logged():
    inner = _ok({"prompt_tokens": 1000, "completion_tokens": 100, "cost": 0.0004})
    budget, logger = Budget(1.0), _ListLogger()
    client = _build(inner, budget, logger)

    await _chat_once(client)

    assert budget.spent_usd == pytest.approx(0.0004)
    log = logger.items[-1]
    assert (log.agent, log.ok, log.cost_source) == ("inspector", True, "provider")
    assert (log.input_tokens, log.output_tokens) == (1000, 100)
    assert log.interview_id == "iv-1"
    assert log.result_type == "tool_loop"
    assert log.request_messages is None and log.response_text is None
    assert len(logger.items) == 1


async def test_price_table_when_no_provider_cost():
    inner = _ok({"prompt_tokens": 1000, "completion_tokens": 100})
    budget, logger = Budget(1.0), _ListLogger()

    await _chat_once(_build(inner, budget, logger))

    assert budget.spent_usd == pytest.approx(1000 * 0.2e-6 + 100 * 0.4e-6)
    assert logger.items[-1].cost_source == "price_table"


async def test_missing_usage_settles_worst_case():
    inner = _ok(None)
    budget, logger = Budget(1.0), _ListLogger()

    await _chat_once(_build(inner, budget, logger))

    assert logger.items[-1].cost_source == "worst_case"
    assert budget.spent_usd == pytest.approx(_worst())


async def test_over_budget_refuses_before_network():
    inner = _ok({"prompt_tokens": 1, "completion_tokens": 1})
    budget, logger = Budget(_worst() / 2), _ListLogger()

    with pytest.raises(LlmBudgetExceeded):
        await _chat_once(_build(inner, budget, logger))

    assert inner.calls == 0
    assert budget.spent_usd == 0
    log = logger.items[-1]
    assert log.ok is False and log.cost_source == "none"
    assert log.cost_usd is None
    assert log.request_messages is None


async def test_http_error_logs_and_raises():
    inner = _Inner(httpx.Response(502, json={"error": {"message": "bad gateway"}}))
    budget, logger = Budget(1.0), _ListLogger()

    with pytest.raises(Exception):
        await _chat_once(_build(inner, budget, logger))

    log = logger.items[-1]
    assert log.ok is False
    assert log.error_type is not None
    assert log.response_text is None and log.request_messages is None
    assert "sk-test-secret" not in (log.error or "")


async def test_request_carries_usage_include_and_max_tokens():
    inner = _ok({"prompt_tokens": 5, "completion_tokens": 5, "cost": 0.0})
    await _chat_once(_build(inner, Budget(1.0), _ListLogger()))

    body = inner.bodies[0]
    assert body["usage"] == {"include": True}
    assert body["max_completion_tokens"] == MAX_TOKENS
    assert body["reasoning"] == {"enabled": False}


def test_missing_key_raises_config_error():
    with pytest.raises(LlmConfigError):
        build_metered_chat_client(
            _settings(), Budget(1.0), _ListLogger(), "iv", env={}
        )


def test_usage_include_only_for_openrouter():
    opts = metered_chat_options(_settings())
    assert opts["extra_body"]["usage"] == {"include": True}
    assert opts["extra_body"]["reasoning"] == {"enabled": False}
    assert opts["max_tokens"] == MAX_TOKENS
    other = metered_chat_options(_settings("https://vllm.example/v1"))
    assert "usage" not in other.get("extra_body", {})


# -- worst-case estimate, failure paths (direct transport calls) ---------------


def _transport(inner_transport, budget, logger):
    """The metering transport itself, to send hand-made request bodies."""
    cfg = _settings().for_agent("inspector")
    return _MeteringTransport(
        cfg, PRICE, budget, logger, "iv-1", "sk-test-secret", inner_transport
    )


async def _send(transport, body: dict[str, Any]) -> httpx.Response:
    async with httpx.AsyncClient(transport=transport) as http:
        return await http.post("https://openrouter.ai/api/v1/chat/completions",
                               json=body)


def _body(**extra: Any) -> dict[str, Any]:
    return {
        "model": MODEL,
        "max_tokens": MAX_TOKENS,
        "messages": [{"role": "user", "content": USER_TEXT}],
        **extra,
    }


async def _reserved(body: dict[str, Any]) -> float:
    """What the transport holds for `body`: no usage in the answer => worst."""
    inner = _ok(None)
    budget = Budget(1.0)
    await _send(_transport(inner.transport, budget, _ListLogger()), body)
    return budget.spent_usd


async def test_tools_schema_raises_the_worst_case_estimate():
    tools = [
        {
            "type": "function",
            "function": {
                "name": "score_competency",
                "description": "d" * 3000,
                "parameters": {"type": "object", "properties": {}},
            },
        }
    ]
    plain = await _reserved(_body())
    with_tools = await _reserved(_body(tools=tools))
    assert with_tools > plain
    expected_chars = len(json.dumps(tools, ensure_ascii=False))
    extra_tokens = estimate_input_tokens([{"content": "x" * expected_chars}])
    assert with_tools - plain == pytest.approx(extra_tokens * 0.2e-6)


async def test_assistant_tool_call_arguments_raise_the_estimate():
    args = json.dumps({"name": "communication", "rationale": "r" * 900})
    history = [
        {"role": "user", "content": USER_TEXT},
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {
                    "id": "c1",
                    "type": "function",
                    "function": {"name": "score_competency", "arguments": args},
                }
            ],
        },
        {"role": "tool", "tool_call_id": "c1", "content": "ok"},
    ]
    without_args = [dict(m) for m in history]
    without_args[1] = {"role": "assistant", "content": None}
    assert await _reserved(_body(messages=history)) > await _reserved(
        _body(messages=without_args)
    )


async def test_streaming_request_is_refused():
    inner = _ok(None)
    transport = _transport(inner.transport, Budget(1.0), _ListLogger())
    with pytest.raises(ValueError, match="streaming"):
        await _send(transport, _body(stream=True))
    assert inner.calls == 0


async def test_inner_transport_error_stays_charged_at_worst_case():
    def boom(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("net down")

    budget, logger = Budget(1.0), _ListLogger()
    transport = _transport(httpx.MockTransport(boom), budget, logger)
    with pytest.raises(httpx.ConnectError):
        await _send(transport, _body())

    assert budget.spent_usd == pytest.approx(_worst())
    log = logger.items[-1]
    assert log.ok is False and log.cost_source == "worst_case"
    assert log.cost_usd == pytest.approx(_worst())


async def test_http_502_charges_worst_case_once_and_hides_provider_body():
    provider_text = "UPSTREAM-SECRET-detail"
    inner = _Inner(httpx.Response(502, json={"error": {"message": provider_text}}))
    budget, logger = Budget(1.0), _ListLogger()
    await _send(_transport(inner.transport, budget, logger), _body())

    assert inner.calls == 1
    assert budget.spent_usd == pytest.approx(_worst())
    log = logger.items[-1]
    assert (log.ok, log.cost_source) == (False, "worst_case")
    assert provider_text not in (log.error or "")
    assert "502" in (log.error or "")


class _BrokenStream(httpx.AsyncByteStream):
    """A response body that fails while being read; records `aclose`."""

    def __init__(self) -> None:
        self.closed = False

    async def __aiter__(self):
        raise httpx.ReadError("connection reset")
        yield b""  # pragma: no cover

    async def aclose(self) -> None:
        self.closed = True


async def test_unreadable_response_is_closed_and_charged_worst_case():
    stream = _BrokenStream()

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, stream=stream)

    budget, logger = Budget(1.0), _ListLogger()
    transport = _transport(httpx.MockTransport(handler), budget, logger)
    with pytest.raises(httpx.ReadError):
        await _send(transport, _body())

    assert stream.closed is True
    assert budget.spent_usd == pytest.approx(_worst())
    assert logger.items[-1].cost_source == "worst_case"


class _ClosingInner(httpx.AsyncBaseTransport):
    """Inner transport that records `aclose` (stands in for the real pool)."""

    def __init__(self) -> None:
        self.closed = False

    async def handle_async_request(self, request: httpx.Request):
        return httpx.Response(200, json=_completion(None))

    async def aclose(self) -> None:
        self.closed = True


async def test_closing_the_chat_client_closes_the_inner_transport():
    inner = _ClosingInner()
    client = build_metered_chat_client(
        _settings(),
        Budget(1.0),
        _ListLogger(),
        "iv-1",
        env={KEY_ENV: "sk-test-secret"},
        inner=inner,
    )
    await client.client.close()
    assert inner.closed is True
