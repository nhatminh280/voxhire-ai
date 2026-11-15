"""Metered chat client for the Inspector tool loop (OpenRouter, no streaming).

The Inspector runs through ``agent_framework``, which calls the model on its
own. This module hands it an ``OpenAIChatCompletionClient`` whose HTTP
transport meters every request: reserve the worst case on the session
``Budget``, call the provider, settle the real cost, and write one
``LlmCallLog`` (``agent="inspector"``). Logs carry counts only, never the
candidate's text (``request_messages`` and ``response_text`` stay ``None``).
"""

import json
import math
import os
import time
from collections.abc import Mapping
from typing import Any

import httpx
from agent_framework.openai import OpenAIChatCompletionClient
from dotenv import load_dotenv
from openai import AsyncOpenAI

from app.contracts import LlmCallLog
from app.llm.budget import Budget, estimate_input_tokens, worst_case_usd
from app.llm.calllog import CallLogger
from app.llm.errors import (
    LlmBudgetExceeded,
    LlmConfigError,
    LlmTransportError,
)
from app.llm.settings import AgentLlmSettings, LlmSettings, Price

AGENT = "inspector"
RESULT_TYPE = "tool_loop"
_DROP_HEADERS = ("content-encoding", "content-length", "transfer-encoding")


def _number(value: Any) -> float | None:
    """A finite non-negative number, else None (bad provider data is ignored)."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value) if math.isfinite(value) and value >= 0 else None


def _count(value: Any) -> int | None:
    number = _number(value)
    return int(number) if number is not None else None


def _cost(usage: Any, price: Price, worst: float) -> tuple[float, str]:
    """Provider cost, else price table, else worst case (no usable usage)."""
    if not isinstance(usage, dict):
        return worst, "worst_case"
    provider = _number(usage.get("cost"))
    if provider is not None:
        return provider, "provider"
    prompt = _count(usage.get("prompt_tokens"))
    completion = _count(usage.get("completion_tokens"))
    if prompt is None or completion is None:
        return worst, "worst_case"
    cost = (
        prompt * price.input_per_m + completion * price.output_per_m
    ) / 1_000_000
    return cost, "price_table"


def _request_tokens(body: dict[str, Any]) -> int:
    """Input tokens of a request, tools included (worst-case reservation).

    ``estimate_input_tokens`` counts message content only, but a tool-loop
    request also carries the tools schema and the arguments of earlier
    assistant tool calls. Both are fed through it as synthetic content
    entries, so they use the same characters-per-token ratio.
    """
    messages = body.get("messages") or []
    extra: list[dict[str, Any]] = []
    tools = body.get("tools")
    if tools:
        extra.append({"content": json.dumps(tools, ensure_ascii=False)})
    for message in messages:
        calls = message.get("tool_calls") if isinstance(message, dict) else None
        for call in calls if isinstance(calls, list) else []:
            function = call.get("function") if isinstance(call, dict) else None
            args = function.get("arguments") if isinstance(function, dict) else None
            if args:
                extra.append({"content": args})
    return estimate_input_tokens([*messages, *extra])


class _MeteringTransport(httpx.AsyncBaseTransport):
    """Charges and logs every request that goes through `inner`."""

    def __init__(
        self,
        cfg: AgentLlmSettings,
        price: Price,
        budget: Budget,
        logger: CallLogger,
        interview_id: str,
        key: str,
        inner: httpx.AsyncBaseTransport,
    ) -> None:
        self._cfg = cfg
        self._price = price
        self._budget = budget
        self._logger = logger
        self._interview_id = interview_id
        self._key = key
        self._inner = inner

    async def aclose(self) -> None:
        """Close the inner transport (httpx only calls this one)."""
        await self._inner.aclose()

    async def handle_async_request(
        self, request: httpx.Request
    ) -> httpx.Response:
        body = json.loads(await request.aread())
        if body.get("stream"):
            raise ValueError("the Inspector client does not support streaming")
        cfg = self._cfg
        max_out = (
            body.get("max_tokens")
            or body.get("max_completion_tokens")
            or cfg.max_tokens
        )
        worst = worst_case_usd(
            self._price,
            _request_tokens(body),
            max_out,
        )
        try:
            self._budget.reserve(worst)
        except LlmBudgetExceeded as err:
            self._log(0.0, None, None, None, "none", err)
            raise
        start = time.monotonic()
        try:
            response = await self._inner.handle_async_request(request)
            try:
                content = await response.aread()
            finally:
                await response.aclose()
        except BaseException as exc:
            # The request may be out: it stays charged at the worst case.
            self._log(
                time.monotonic() - start, None, None, worst, "worst_case", exc
            )
            raise
        total = time.monotonic() - start
        usage = self._usage(content)
        cost, source = _cost(usage, self._price, worst)
        self._budget.settle(worst, cost)
        err: BaseException | None = None
        if response.status_code >= 400:
            err = LlmTransportError(f"HTTP {response.status_code}")
        usage = usage if isinstance(usage, dict) else {}
        self._log(
            total,
            _count(usage.get("prompt_tokens")),
            _count(usage.get("completion_tokens")),
            cost,
            source,
            err,
        )
        headers = [
            (k, v)
            for k, v in response.headers.items()
            if k.lower() not in _DROP_HEADERS
        ]
        return httpx.Response(
            response.status_code,
            headers=headers,
            content=content,
            request=request,
        )

    @staticmethod
    def _usage(content: bytes) -> Any:
        try:
            data = json.loads(content)
        except ValueError:
            return None
        return data.get("usage") if isinstance(data, dict) else None

    def _log(
        self,
        total_s: float,
        input_tokens: int | None,
        output_tokens: int | None,
        cost: float | None,
        source: str,
        err: BaseException | None,
    ) -> None:
        text = str(err).replace(self._key, "***")[:500] if err else None
        self._logger.write(
            LlmCallLog(
                ts=time.time(),
                interview_id=self._interview_id,
                agent=AGENT,
                base_url=self._cfg.base_url,
                model=self._cfg.model,
                result_type=RESULT_TYPE,
                ttft_s=None,
                total_s=total_s,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                cost_usd=cost,
                cost_source=source,  # type: ignore[arg-type]
                ok=err is None,
                error_type=type(err).__name__ if err else None,
                error=text,
                request_messages=None,
                response_text=None,
            )
        )


def build_metered_chat_client(
    settings: LlmSettings,
    budget: Budget,
    logger: CallLogger,
    interview_id: str,
    env: Mapping[str, str] | None = None,
    inner: httpx.AsyncBaseTransport | None = None,
) -> OpenAIChatCompletionClient:
    """Chat client of the `inspector` agent whose every call is metered.

    The API key comes from the env var named by the agent's `api_key_env`
    (`.env` is loaded when `env` is not given); a missing key is an
    `LlmConfigError`. `inner` replaces the real network transport (tests).
    """
    cfg = settings.for_agent(AGENT)
    if env is None:
        load_dotenv()  # key may live in .env (git-ignored)
    key = (os.environ if env is None else env).get(cfg.api_key_env)
    if not key:
        raise LlmConfigError(
            f"Environment variable {cfg.api_key_env} (API key of agent "
            f"{AGENT!r}) is not set"
        )
    price = settings.prices.get(cfg.model)
    if price is None:
        raise LlmConfigError(f"No price for model {cfg.model!r}")
    transport = _MeteringTransport(
        cfg,
        price,
        budget,
        logger,
        interview_id,
        key,
        inner or httpx.AsyncHTTPTransport(),
    )
    # An explicit `transport=` already makes httpx ignore env proxy settings
    # (they only build default mounts); trust_env=False just states it.
    http_client = httpx.AsyncClient(
        transport=transport, timeout=cfg.timeout_s, trust_env=False
    )
    async_client = AsyncOpenAI(
        base_url=cfg.base_url,
        api_key=key,
        max_retries=0,  # one request = one metered, logged call
        http_client=http_client,
    )
    return OpenAIChatCompletionClient(model=cfg.model, async_client=async_client)


def metered_chat_options(settings: LlmSettings) -> dict[str, Any]:
    """Run options of the `inspector` agent (OpenRouter: ask for the cost)."""
    cfg = settings.for_agent(AGENT)
    options: dict[str, Any] = {
        "temperature": cfg.temperature,
        "max_tokens": cfg.max_tokens,
    }
    extra_body = dict(cfg.extra_body)
    if "openrouter.ai" in cfg.base_url:
        extra_body["usage"] = {"include": True}
    if extra_body:
        options["extra_body"] = extra_body
    return options
