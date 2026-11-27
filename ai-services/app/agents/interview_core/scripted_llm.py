"""A scripted fake LLM for scenarios: a real ``LlmClient`` over ``httpx.MockTransport``.

No network, no real key, no call-log file. Generation requests take the next
item of ``turns`` and guard requests the next item of ``guards``; when a queue
is empty the model picks the first allowed move with a numbered question, and
the guard says ``{"ok": true}``.
"""

from __future__ import annotations

import json
from typing import Any

import httpx

from app.contracts import LlmCallLog
from app.llm.budget import Budget
from app.llm.client import LlmClient
from app.llm.settings import AgentLlmSettings, LlmSettings, Price

SCRIPTED_KEY_ENV = "SCRIPTED_KEY"
_MODELS = {"interview": "scripted/interview", "interview_fallback": "scripted/fallback",
           "guard": "scripted/guard"}
_USAGE = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}


class _NoLog:
    """Call logger that writes nothing (scenario runs create no files)."""

    def write(self, entry: LlmCallLog) -> None:
        return None


def scripted_settings() -> LlmSettings:
    """Settings built in code (independent of configs/llm.toml); every price is 0."""
    def agent(model: str) -> AgentLlmSettings:
        return AgentLlmSettings(base_url="http://scripted.invalid/v1", api_key_env=SCRIPTED_KEY_ENV,
                                model=model, max_tokens=256)

    return LlmSettings(agents={name: agent(m) for name, m in _MODELS.items()},
                       prices={m: Price(input_per_m=0, output_per_m=0) for m in _MODELS.values()},
                       budget_usd=1.0)


def _sse(payload: dict[str, Any]) -> httpx.Response:
    def chunk(choices: list[dict[str, Any]], usage: dict[str, Any] | None = None) -> str:
        body: dict[str, Any] = {"id": "scripted", "object": "chat.completion.chunk", "created": 0,
                                "model": "scripted", "choices": choices}
        if usage is not None:
            body["usage"] = usage
        return f"data: {json.dumps(body, ensure_ascii=False)}\n\n"

    text = json.dumps(payload, ensure_ascii=False)
    lines = [chunk([{"index": 0, "delta": {"content": text}, "finish_reason": None}]),
             chunk([{"index": 0, "delta": {}, "finish_reason": "stop"}]), chunk([], _USAGE),
             "data: [DONE]\n\n"]
    return httpx.Response(200, content="".join(lines).encode("utf-8"),
                          headers={"content-type": "text/event-stream"})


def scripted_client(settings: LlmSettings, turns: list[dict[str, Any]],
                    guards: list[dict[str, Any]]) -> LlmClient:
    """An ``LlmClient`` answering from ``turns`` (generation) and ``guards`` (guard)."""
    turn_queue, guard_queue = list(turns), list(guards)
    guard_model = settings.agents["guard"].model
    count = {"gen": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        if body["model"] == guard_model:  # generation agents never share the guard's model
            item = guard_queue.pop(0) if guard_queue else {"ok": True}
            return _sse(item)
        count["gen"] += 1
        item = turn_queue.pop(0) if turn_queue else None
        if item is not None and "error" in item:
            return httpx.Response(int(item["error"]), json={"error": "scripted failure"})
        prop = body["response_format"]["json_schema"]["schema"]["properties"]["move"]
        allowed = prop.get("enum") or [prop["const"]]
        if item is None:
            item = {"move": allowed[0], "question": f"Bạn nói cụ thể hơn được không, lượt {count['gen']}?"}
        move = item["move"]
        if move not in allowed:  # a scenario authoring mistake: say so instead of hiding it
            raise ValueError(f"scripted move {move!r} is not allowed here; allowed: {list(allowed)}")
        return _sse({"move": move, "question": item["question"]})

    interview_env = settings.agents["interview"].api_key_env
    return LlmClient(settings, Budget(1e6), _NoLog(),  # type: ignore[arg-type]
                     http_client=httpx.Client(transport=httpx.MockTransport(handler)),
                     env={interview_env: "dummy-key-not-real"})
