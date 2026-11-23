"""Helpers that fake an OpenAI-compatible streaming endpoint (not a test file)."""

import json
from collections.abc import Callable
from typing import Any

import httpx


def _chunk(
    choices: list[dict[str, Any]],
    usage: dict[str, Any] | None = None,
    provider: str | None = None,
):
    body: dict[str, Any] = {
        "id": "chatcmpl-test",
        "object": "chat.completion.chunk",
        "created": 0,
        "model": "m",
        "choices": choices,
    }
    if provider is not None:  # OpenRouter names the serving provider
        body["provider"] = provider
    if usage is not None:
        body["usage"] = usage
    return body


def sse_chunks(
    texts: list[str],
    usage: dict[str, Any] | None = None,
    finish_reason: str = "stop",
    provider: str | None = None,
) -> bytes:
    """Build an SSE body: one chunk per text, a finish chunk, a usage chunk."""
    chunks = [
        _chunk(
            [{"index": 0, "delta": {"content": t}, "finish_reason": None}],
            provider=provider,
        )
        for t in texts
    ]
    chunks.append(
        _chunk(
            [{"index": 0, "delta": {}, "finish_reason": finish_reason}],
            provider=provider,
        )
    )
    if usage is not None:
        chunks.append(_chunk([], usage, provider))
    lines = [
        f"data: {json.dumps(c, ensure_ascii=False)}\n\n" for c in chunks
    ]
    lines.append("data: [DONE]\n\n")
    return "".join(lines).encode("utf-8")


def fake_http(
    handler: Callable[[httpx.Request], httpx.Response],
) -> httpx.Client:
    """An httpx client whose requests are answered by `handler`."""
    return httpx.Client(transport=httpx.MockTransport(handler))


def sse_response(body: bytes) -> httpx.Response:
    """Wrap an SSE body as a 200 event-stream response."""
    return httpx.Response(
        200, content=body, headers={"content-type": "text/event-stream"}
    )
