"""LlmClient success path: stream, parse, price, log."""

import json
from pathlib import Path

import httpx
import pytest
from pydantic import BaseModel

from app.llm.budget import Budget, estimate_input_tokens, worst_case_usd
from app.llm.calllog import CallLogger
from app.llm.client import LlmClient
from app.llm.errors import LlmConfigError
from app.llm.settings import AgentLlmSettings, LlmSettings, Price
from test.orchestrator.llm_fakes import fake_http, sse_chunks, sse_response


class Reply(BaseModel):
    move: str
    question: str


ANSWER = '{"move":"làm rõ","question":"Bạn đặt index trên cột nào?"}'
USAGE = {
    "prompt_tokens": 120,
    "completion_tokens": 20,
    "total_tokens": 140,
    "cost": 0.00002,
}
MESSAGES = [{"role": "user", "content": "Tôi dùng Postgres."}]


def agent_cfg(**over) -> AgentLlmSettings:
    data = dict(
        base_url="https://a.example.test/v1",
        api_key_env="TEST_KEY",
        model="m",
        max_tokens=100,
    )
    data.update(over)
    return AgentLlmSettings(**data)


def make_client(tmp_path, handler, agents=None, **kw):
    settings = LlmSettings(
        agents=agents or {"interview": agent_cfg()},
        prices={"m": Price(input_per_m=0.2, output_per_m=0.4)},
        budget_usd=5.0,
        log_path=str(tmp_path / "calls.jsonl"),
    )
    budget = Budget(5.0)
    client = LlmClient(
        settings,
        budget,
        CallLogger(tmp_path / "calls.jsonl", True),
        http_client=fake_http(handler),
        env=kw.pop("env", {"TEST_KEY": "k"}),
    )
    return client, budget


def log_lines(tmp_path) -> list[dict]:
    text = (tmp_path / "calls.jsonl").read_text(encoding="utf-8")
    return [json.loads(line) for line in text.splitlines()]


def ok_handler(usage=USAGE):
    return lambda request: sse_response(sse_chunks(
        [ANSWER[:10], ANSWER[10:30], ANSWER[30:]], usage
    ))


def test_streams_and_returns_the_parsed_result(tmp_path):
    client, _ = make_client(tmp_path, ok_handler())
    result = client.call("interview", MESSAGES, Reply)
    assert result == Reply(
        move="làm rõ", question="Bạn đặt index trên cột nào?"
    )
    (line,) = log_lines(tmp_path)
    assert line["ok"] is True
    assert line["input_tokens"] == 120
    assert line["output_tokens"] == 20
    assert line["cost_usd"] == 0.00002
    assert line["cost_source"] == "provider"
    assert line["ttft_s"] is not None
    assert line["request_messages"]
    assert line["response_text"] == ANSWER


def test_cost_falls_back_to_the_price_table(tmp_path):
    usage = {"prompt_tokens": 120, "completion_tokens": 20, "total_tokens": 140}
    client, budget = make_client(tmp_path, ok_handler(usage))
    client.call("interview", MESSAGES, Reply)
    expected = 120 * 0.2 / 1e6 + 20 * 0.4 / 1e6
    (line,) = log_lines(tmp_path)
    assert line["cost_usd"] == pytest.approx(expected)
    assert line["cost_source"] == "price_table"
    assert budget.spent_usd == pytest.approx(expected)


def test_request_carries_model_schema_and_no_key_in_log(tmp_path):
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = json.loads(request.content)
        seen["auth"] = request.headers["authorization"]
        return sse_response(sse_chunks([ANSWER], USAGE))

    client, _ = make_client(tmp_path, handler, agents={"interview": agent_cfg(base_url="https://openrouter.ai/api/v1")})
    client.call("interview", MESSAGES, Reply)
    body = seen["body"]
    assert body["model"] == "m"
    assert body["stream"] is True
    assert body["response_format"]["type"] == "json_schema"
    assert body["usage"]["include"] is True  # OpenRouter reports the cost when asked
    assert seen["auth"] == "Bearer k"
    log_text = (tmp_path / "calls.jsonl").read_text(encoding="utf-8")
    assert "Bearer" not in log_text


def test_usage_field_is_sent_only_to_openrouter(tmp_path):
    for base, expected in (("https://api.groq.com/openai/v1", False), ("https://a.example.test/v1", False),
                           ("https://openrouter.ai/api/v1", True)):
        seen = {}

        def handler(request: httpx.Request) -> httpx.Response:
            seen["body"] = json.loads(request.content)
            return sse_response(sse_chunks([ANSWER], USAGE))

        client, _ = make_client(tmp_path, handler, agents={"interview": agent_cfg(base_url=base)})
        client.call("interview", MESSAGES, Reply)
        assert ("usage" in seen["body"]) is expected, base
        assert seen["body"]["stream_options"] == {"include_usage": True}  # standard field, kept for everyone


def test_object_mode_puts_the_schema_in_a_system_message(tmp_path):
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = json.loads(request.content)
        return sse_response(sse_chunks([ANSWER], USAGE))

    client, _ = make_client(
        tmp_path,
        handler,
        agents={"interview": agent_cfg(json_mode="object")},
    )
    client.call("interview", MESSAGES, Reply)
    body = seen["body"]
    assert body["response_format"] == {"type": "json_object"}
    assert body["messages"][0]["role"] == "system"
    assert "question" in body["messages"][0]["content"]


def test_switching_provider_is_config_only(tmp_path):
    hosts = []

    def handler(request: httpx.Request) -> httpx.Response:
        hosts.append(request.url.host)
        return sse_response(sse_chunks([ANSWER], USAGE))

    client, _ = make_client(
        tmp_path,
        handler,
        agents={
            "interview": agent_cfg(),
            "planning": agent_cfg(base_url="https://b.example.test/v1"),
        },
    )
    for agent in ("interview", "planning"):
        client.call(agent, MESSAGES, Reply)
    assert hosts == ["a.example.test", "b.example.test"]


def test_missing_key_env_var_is_a_config_error_before_any_request(tmp_path):
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return sse_response(sse_chunks([ANSWER], USAGE))

    client, _ = make_client(tmp_path, handler, env={})
    with pytest.raises(LlmConfigError, match="TEST_KEY") as info:
        client.call("interview", MESSAGES, Reply)
    assert calls == []
    (line,) = log_lines(tmp_path)
    assert line["cost_source"] == "none" and line["cost_usd"] is None
    assert info.value.record is not None and info.value.record.ok is False


def test_each_agent_gets_its_own_timeout_on_a_shared_provider(tmp_path):
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.extensions["timeout"]["read"])
        return sse_response(sse_chunks([ANSWER], USAGE))

    client, _ = make_client(
        tmp_path,
        handler,
        agents={
            "interview": agent_cfg(timeout_s=10.0),
            "planning": agent_cfg(timeout_s=60.0),
        },
    )
    for agent in ("interview", "planning"):
        client.call(agent, MESSAGES, Reply)
    assert seen == [10.0, 60.0]


def test_missing_usage_is_charged_the_worst_case(tmp_path):
    client, budget = make_client(
        tmp_path,
        lambda request: sse_response(sse_chunks([ANSWER], usage=None)),
    )
    client.call("interview", MESSAGES, Reply)
    worst = worst_case_usd(
        Price(input_per_m=0.2, output_per_m=0.4),
        estimate_input_tokens(MESSAGES),
        100,
    )
    (line,) = log_lines(tmp_path)
    assert line["cost_source"] == "worst_case"
    assert line["cost_usd"] == pytest.approx(worst)
    assert budget.spent_usd == pytest.approx(worst)


def test_call_with_record_returns_what_was_logged(tmp_path):
    client, _ = make_client(tmp_path, ok_handler())
    result, record = client.call_with_record("interview", MESSAGES, Reply)
    assert result == Reply(
        move="làm rõ", question="Bạn đặt index trên cột nào?"
    )
    (line,) = log_lines(tmp_path)
    assert record.ok is True
    assert record.input_tokens == line["input_tokens"] == 120
    assert record.output_tokens == line["output_tokens"] == 20
    assert record.cost_usd == line["cost_usd"] == 0.00002
    assert record.cost_source == line["cost_source"] == "provider"
    assert record.total_s == line["total_s"]


def test_settings_property_is_read_only(tmp_path):
    client, _ = make_client(tmp_path, ok_handler())
    assert client.settings.for_agent("interview").model == "m"
    with pytest.raises(AttributeError):
        client.settings = None


PINNED = {"order": ["friendli", "coreweave"], "allow_fallbacks": True}


def body_handler(bodies, provider=None):
    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return sse_response(sse_chunks([ANSWER], USAGE, provider=provider))

    return handler


def test_provider_logged_from_stream_chunk(tmp_path):
    client, _ = make_client(tmp_path, body_handler([], provider="Friendli"))
    _, record = client.call_with_record("interview", MESSAGES, Reply)
    assert record.provider == "Friendli"  # as returned, not lower-cased
    (line,) = log_lines(tmp_path)
    assert line["provider"] == "Friendli"


def test_provider_absent_logs_none(tmp_path):
    # A non-OpenRouter server (self-hosted vLLM) names no provider.
    client, _ = make_client(tmp_path, ok_handler())
    _, record = client.call_with_record("interview", MESSAGES, Reply)
    assert record.provider is None
    (line,) = log_lines(tmp_path)
    assert line["provider"] is None


def test_shipped_interview_and_guard_send_no_provider_pin(tmp_path):
    # pin dropped 07/12: slower than OpenRouter default over 4 nights (ghim-nha-cung-cap-2026-12-07.md)
    from app.llm.settings import load_settings

    shipped = load_settings(
        Path(__file__).resolve().parents[3] / "configs" / "llm.toml"
    )
    for name, agent in shipped.agents.items():
        # the inspector only drops NextBit (no question scores, bias check 03/12) and
        # CoreWeave (all failed first calls cut at 8,192 tokens, 06/12); it pins nothing
        # the two candidate-ranking agents also drop Inworld, Modal and ModelRun (ran on to the token limit / answered
        # empty, measured 19/12; docs/orchestrator/thiet-ke-xep-hang-ung-vien.md)
        rank_ignore = {"sort": "throughput", "ignore": ["inworld", "modal", "modelrun", "nextbit", "coreweave"]}
        expected = {"inspector": {"ignore": ["nextbit", "coreweave"]}, "rank_school": rank_ignore, "rank": rank_ignore, "rank_pair": rank_ignore, "rank_jd": rank_ignore}.get(name)
        assert agent.extra_body.get("provider") == expected, name
    bodies = []
    settings = shipped.model_copy(
        update={"log_path": str(tmp_path / "calls.jsonl")}
    )
    client = LlmClient(
        settings,
        Budget(5.0),
        CallLogger(tmp_path / "calls.jsonl", True),
        http_client=fake_http(body_handler(bodies)),
        env={"OPENROUTER_API_KEY": "k"},
    )
    for agent in ("interview", "guard", "interview_fallback"):
        client.call(agent, MESSAGES, Reply)
    interview, guard, fallback = bodies
    assert "provider" not in interview and "provider" not in guard
    assert interview["reasoning"] == guard["reasoning"] == {"enabled": False}
    assert "provider" not in fallback


def test_provider_override_rotates_order_and_ignores_by_config_name(tmp_path):
    bodies = []
    client, _ = make_client(
        tmp_path, body_handler(bodies),
        agents={"interview": agent_cfg(extra_body={"provider": PINNED})},
    )
    client.call_with_record("interview", MESSAGES, Reply, provider_rotate=1)
    client.call_with_record(
        "interview", MESSAGES, Reply,
        provider_rotate=1, provider_ignore=("Friendli",),
    )
    client.call_with_record(
        "interview", MESSAGES, Reply,
        provider_rotate=2, provider_ignore=("Friendli", "DeepInfra", "friendli"),
    )
    client.call_with_record("interview", MESSAGES, Reply)
    rotated, ignored, twice, plain = (b["provider"] for b in bodies)
    assert rotated == {"order": ["coreweave", "friendli"], "allow_fallbacks": True}
    assert ignored == {"order": ["coreweave", "friendli"], "allow_fallbacks": True,
                       "ignore": ["friendli"]}
    # "DeepInfra" is not in the pinned order: a display name is not a slug, so it is dropped
    assert twice == {"order": ["friendli", "coreweave"], "allow_fallbacks": True,
                     "ignore": ["friendli"]}
    assert plain == PINNED
    assert client.settings.for_agent("interview").extra_body == {"provider": PINNED}


def test_agents_without_provider_unchanged(tmp_path):
    bodies = []
    extra = {"reasoning": {"enabled": False}}
    client, _ = make_client(
        tmp_path, body_handler(bodies),
        agents={"interview": agent_cfg(extra_body=extra)},
    )
    client.call_with_record(
        "interview", MESSAGES, Reply,
        provider_rotate=1, provider_ignore=("Friendli",),
    )
    (body,) = bodies
    assert "provider" not in body and "ignore" not in body
    assert body["reasoning"] == {"enabled": False}
