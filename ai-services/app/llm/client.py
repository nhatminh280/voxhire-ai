"""LlmClient: one call to an OpenAI-compatible model, typed, priced, logged."""

import json
import os
import re
import threading
import uuid
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, TypeVar

import httpx
import openai
from dotenv import load_dotenv
from pydantic import BaseModel, ValidationError

from app.contracts import LlmCallLog
from app.llm.budget import Budget, estimate_input_tokens, worst_case_usd
from app.llm.calllog import CallLogger
from app.llm.errors import (
    LlmBudgetExceeded,
    LlmConfigError,
    LlmError,
    LlmOutputError,
    LlmTimeout,
    LlmTransportError,
)
from app.llm.settings import AgentLlmSettings, LlmSettings, Price

T = TypeVar("T", bound=BaseModel)


@dataclass
class _Streamed:
    """What one streamed model answer yielded."""

    text: str
    finish_reason: str | None
    usage: Any
    ttft_s: float | None
    total_s: float


@dataclass
class _Progress:
    """What has arrived so far; survives a failure so it can be charged."""

    start: float = 0.0
    parts: list[str] = field(default_factory=list)
    finish: str | None = None
    usage: Any = None
    ttft: float | None = None
    sent: bool = False  # the request may have reached the provider
    provider: str | None = None  # serving provider named by OpenRouter


# floor for a caller-imposed cap: the HTTP client rejects a zero or negative timeout
_MIN_TIMEOUT_S = 0.05
_FENCE_TAG = re.compile(r"[A-Za-z0-9_+-]*")


def _strip_fence(text: str) -> str:
    """Remove one outer ``` fence (with optional language tag), if any."""
    s = text.strip()
    if s.startswith("```") and s.endswith("```") and len(s) >= 6:
        inner = s[3:-3]
        # A language tag ("json") may sit right before the body, with or
        # without a newline; JSON itself never starts with a letter here.
        tag = _FENCE_TAG.match(inner)
        if tag and tag.group() and not inner.lstrip().startswith(("{", "[")):
            inner = inner[tag.end():]
        return inner.strip()
    return s


def _usage_option(base_url: str) -> dict[str, Any]:
    """OpenRouter reports the cost of a call when asked; other providers (Groq...) may answer 400 to the unknown field."""
    return {"usage": {"include": True}} if "openrouter.ai" in base_url else {}


def _steer(
    extra_body: dict[str, Any], rotate: int, ignore: Sequence[str]
) -> dict[str, Any]:
    """Route a retry away from a provider that just failed (OpenRouter).

    `order` is rotated left by `rotate`; each name in `ignore` that matches
    an `order` entry (case-insensitively) joins `provider.ignore` spelled as
    in `order`. Other names are dropped: OpenRouter returns display names
    ("DeepInfra") but routes by slug. Only agents whose config pins a
    `provider` routing are changed; `allow_fallbacks` and the rest are kept.
    """
    route = extra_body.get("provider")
    if not isinstance(route, dict) or not (rotate or ignore):
        return extra_body
    route = dict(route)
    order = list(route.get("order") or [])
    if order and rotate:
        k = rotate % len(order)
        route["order"] = order = order[k:] + order[:k]
    skip = list(route.get("ignore") or [])
    for name in ignore:
        low = name.lower()
        slug = next((p for p in order if p.lower() == low), None)
        if slug is not None and all(p.lower() != low for p in skip):
            skip.append(slug)
    if skip:
        route["ignore"] = skip
    return {**extra_body, "provider": route}


class LlmClient:
    """Calls the model configured for an agent and returns a validated model."""

    def __init__(
        self,
        settings: LlmSettings,
        budget: Budget | None = None,
        logger: CallLogger | None = None,
        *,
        http_client: httpx.Client | None = None,
        env: Mapping[str, str] | None = None,
        clock: Callable[[], float] = time.monotonic,
        wall: Callable[[], float] = time.time,
    ):
        self._settings = settings
        self._budget = budget or Budget(settings.budget_usd)
        self._logger = logger or CallLogger(
            settings.log_path,
            settings.log_content,
            settings.log_max_bytes,
            settings.log_backups,
        )
        self._http_client = http_client
        if env is None:
            load_dotenv()  # key may live in .env (git-ignored)
        self._env = os.environ if env is None else env
        self._clock = clock
        self._wall = wall
        self._sdk: dict[tuple[str, str], openai.OpenAI] = {}
        self._sdk_lock = threading.Lock()

    @property
    def settings(self) -> LlmSettings:
        """The settings this client was built with (read-only)."""
        return self._settings

    def call(
        self,
        agent: str,
        messages: list[dict[str, Any]],
        result_type: type[T],
        *,
        interview_id: str | None = None,
    ) -> T:
        """Like `call_with_record`, returning only the validated answer."""
        return self.call_with_record(
            agent, messages, result_type, interview_id=interview_id
        )[0]

    def call_with_record(
        self,
        agent: str,
        messages: list[dict[str, Any]],
        result_type: type[T],
        *,
        interview_id: str | None = None,
        provider_rotate: int = 0,
        provider_ignore: Sequence[str] = (),
        timeout_s: float | None = None,
    ) -> tuple[T, LlmCallLog]:
        """Ask `agent`'s model; return the answer and its call record.

        `provider_rotate` / `provider_ignore` steer this one call away from
        a provider that just failed (see `_steer`); agents without a pinned
        `provider` in their config ignore them.
        `timeout_s` caps this call (total and first token) below the agent's
        configured timeouts, e.g. by the time left in a turn; a non-positive
        value is clamped to `_MIN_TIMEOUT_S`, so the call fails fast.
        Every failure raises an `LlmError` subclass (its `record` attribute
        holds the logged entry) and writes one log line.
        A call that may have reached the provider is charged: the tokens it
        reported, else the worst case. Calls that never left the process
        (config, budget) are not charged.
        """
        cfg = self._settings.for_agent(agent)
        steered = _steer(cfg.extra_body, provider_rotate, provider_ignore)
        if steered is not cfg.extra_body:
            cfg = cfg.model_copy(update={"extra_body": steered})
        if timeout_s is not None:
            t = max(timeout_s, _MIN_TIMEOUT_S)
            cfg = cfg.model_copy(update={
                "timeout_s": min(cfg.timeout_s, t),
                "first_token_timeout_s": min(cfg.first_token_timeout_s or t, t),
            })
        ctx = (cfg, agent, interview_id, result_type, uuid.uuid4().hex)
        key = self._env.get(cfg.api_key_env)
        if not key:
            err = LlmConfigError(
                f"Environment variable {cfg.api_key_env} (API key of agent "
                f"{agent!r}) is not set"
            )
            self._log_failure(ctx, messages, _Progress(), err, None, None)
            raise err
        price = self._settings.prices[cfg.model]
        sent = self._build_messages(cfg, messages, result_type)
        worst = worst_case_usd(price, estimate_input_tokens(sent), cfg.max_tokens)
        try:
            self._budget.reserve(worst)
        except LlmBudgetExceeded as err:
            self._log_failure(ctx, sent, _Progress(), err, None, None)
            raise
        progress = _Progress()
        try:
            self._stream(cfg, key, sent, result_type, progress)
        except BaseException as exc:
            # The request may be out: charge what the provider reported.
            cost, source = self._cost(progress.usage, price, worst)
            self._budget.settle(worst, cost)
            err = self._map_error(exc, key)
            self._log_failure(ctx, sent, progress, err, cost, source)
            if err is exc or not isinstance(exc, Exception):
                raise
            raise err from exc
        cost, source = self._cost(progress.usage, price, worst)
        self._budget.settle(worst, cost)
        text = "".join(progress.parts)
        try:
            result = self._parse(text, progress.finish, result_type)
        except LlmOutputError as err:
            self._log_failure(ctx, sent, progress, err, cost, source)
            raise
        record = self._log(ctx, sent, progress, cost, source, ok=True)
        return result, record

    @staticmethod
    def _parse(text: str, finish: str | None, result_type: type[T]) -> T:
        """Validate the answer; any defect is an `LlmOutputError`."""
        head = text[:200]
        if finish == "length":
            raise LlmOutputError(
                f"answer cut off at max_tokens; first 200 chars: {head!r}"
            )
        if not text.strip():
            raise LlmOutputError("model returned an empty answer")
        try:
            return result_type.model_validate_json(_strip_fence(text))
        except ValidationError as exc:
            raise LlmOutputError(
                f"answer is not a valid {result_type.__name__} ({exc}); "
                f"first 200 chars: {head!r}"
            ) from exc

    @staticmethod
    def _map_error(exc: BaseException, key: str) -> BaseException:
        """Translate SDK and network errors; the API key is scrubbed."""
        if isinstance(exc, LlmError):
            return exc
        status: int | None = None
        if isinstance(exc, openai.APIStatusError):
            status = exc.status_code
            reason = f"HTTP {exc.status_code}: {exc.message}"
        elif isinstance(exc, openai.APITimeoutError | httpx.TimeoutException):
            reason = f"request timed out: {exc}"
        elif isinstance(exc, openai.APIConnectionError | httpx.HTTPError):
            reason = f"connection failed: {exc}"
        elif isinstance(exc, openai.APIError):
            # An {"error": ...} chunk inside a 200 stream (e.g. OpenRouter).
            body = exc.body if isinstance(exc.body, dict) else {}
            reason = f"provider error {body.get('code', '?')}: {exc.message}"
        elif isinstance(exc, json.JSONDecodeError):
            reason = f"malformed stream data: {exc}"
        else:
            return exc
        return LlmTransportError(reason.replace(key, "***")[:500], status_code=status)

    @staticmethod
    def _build_messages(
        cfg: AgentLlmSettings,
        messages: list[dict[str, Any]],
        result_type: type[BaseModel],
    ) -> list[dict[str, Any]]:
        if cfg.json_mode != "object":
            return list(messages)
        schema = json.dumps(result_type.model_json_schema(), ensure_ascii=False)
        system = {
            "role": "system",
            "content": f"Reply with one JSON object matching this JSON "
            f"schema, and nothing else:\n{schema}",
        }
        return [system, *messages]

    def _client_for(self, cfg: AgentLlmSettings, key: str) -> openai.OpenAI:
        ident = (cfg.base_url, cfg.api_key_env)
        with self._sdk_lock:
            client = self._sdk.get(ident)
            if client is None:
                client = openai.OpenAI(
                    base_url=cfg.base_url,
                    api_key=key,
                    max_retries=0,  # only the runner retries
                    http_client=self._http_client,
                )
                self._sdk[ident] = client
            return client

    def _stream(
        self,
        cfg: AgentLlmSettings,
        key: str,
        messages: list[dict[str, Any]],
        result_type: type[BaseModel],
        progress: _Progress,
    ) -> None:
        """Stream the answer into `progress`; always closes the stream."""
        if cfg.json_mode == "schema":
            response_format: dict[str, Any] = {
                "type": "json_schema",
                "json_schema": {
                    "name": result_type.__name__,
                    "schema": result_type.model_json_schema(),
                    "strict": False,
                },
            }
        else:
            response_format = {"type": "json_object"}
        progress.start = start = self._clock()
        progress.sent = True
        first_s = cfg.first_token_timeout_s
        guard_first = first_s is not None and first_s < cfg.timeout_s
        # Per read; the watchdog below enforces the total. With a first-token
        # deadline the wait for headers is bounded by it too.
        http_timeout: Any = cfg.timeout_s
        if guard_first:
            http_timeout = httpx.Timeout(
                cfg.timeout_s, connect=first_s, read=first_s
            )
        try:
            stream = self._client_for(cfg, key).chat.completions.create(
                model=cfg.model,
                messages=messages,
                temperature=cfg.temperature,
                max_tokens=cfg.max_tokens,
                timeout=http_timeout,
                stream=True,
                stream_options={"include_usage": True},
                response_format=response_format,
                extra_body={**_usage_option(cfg.base_url), **cfg.extra_body},
            )
        except openai.APITimeoutError as exc:
            if guard_first:  # no response headers within the first deadline
                raise LlmTimeout(
                    f"no first token within {first_s:g}s of sending"
                ) from exc
            raise
        fired = threading.Event()
        first_cut = threading.Event()  # the cut was the first-token deadline

        def _expire(first: bool) -> None:
            """Watchdog: keepalive comments never reach the loop below."""
            if first:
                first_cut.set()
            fired.set()
            try:
                stream.response.close()  # unblocks a read in the other thread
            except Exception:  # best effort
                pass

        def _arm(delay: float, first: bool) -> threading.Timer:
            timer = threading.Timer(max(delay, 0.0), _expire, args=(first,))
            timer.daemon = True
            timer.start()
            return timer

        def _timeout() -> LlmTimeout:
            if first_cut.is_set():
                return LlmTimeout(
                    f"no first token within {first_s:g}s of sending"
                )
            return LlmTimeout(f"call exceeded its {cfg.timeout_s:g}s deadline")

        # One timer: first-token deadline until a token arrives, then total.
        watchdog = _arm(
            (first_s if guard_first else cfg.timeout_s)
            - (self._clock() - start),
            guard_first,
        )
        try:
            for chunk in stream:
                if progress.provider is None:  # OpenRouter-only field
                    extra = getattr(chunk, "model_extra", None) or {}
                    name = extra.get("provider")
                    if isinstance(name, str) and name:
                        progress.provider = name
                if chunk.usage is not None:
                    progress.usage = chunk.usage
                for choice in chunk.choices:
                    text = choice.delta.content
                    if text:
                        if progress.ttft is None:
                            progress.ttft = self._clock() - start
                            if guard_first:  # re-arm for the total deadline
                                watchdog.cancel()
                                watchdog.join()
                                if fired.is_set():  # cut raced the token
                                    raise _timeout()
                                watchdog = _arm(
                                    cfg.timeout_s - (self._clock() - start),
                                    False,
                                )
                        progress.parts.append(text)
                    if choice.finish_reason:
                        progress.finish = choice.finish_reason
                if self._clock() - start > cfg.timeout_s:
                    raise _timeout()
        except LlmTimeout:
            raise
        except Exception as exc:
            if fired.is_set():  # the watchdog closed the stream under us
                raise _timeout() from exc
            if guard_first and progress.ttft is None and isinstance(
                exc, httpx.TimeoutException
            ):  # read timeout is the first-token deadline until a token
                first_cut.set()
                raise _timeout() from exc
            raise
        finally:
            watchdog.cancel()
            watchdog.join()
            try:
                stream.close()
            except Exception:  # already closed by the watchdog
                pass
        if fired.is_set() and progress.finish is None:
            raise _timeout()

    @staticmethod
    def _cost(usage: Any, price: Price, worst: float) -> tuple[float, str]:
        """Provider cost, else price table, else worst case (no usage)."""
        if usage is None:
            return worst, "worst_case"
        extra = getattr(usage, "model_extra", None) or {}
        provider = extra.get("cost", getattr(usage, "cost", None))
        if provider is not None:
            return float(provider), "provider"
        cost = (
            usage.prompt_tokens * price.input_per_m
            + usage.completion_tokens * price.output_per_m
        ) / 1_000_000
        return cost, "price_table"


    def _log_failure(
        self,
        ctx: tuple[AgentLlmSettings, str, str | None, type[BaseModel], str],
        messages: list[dict[str, Any]],
        progress: _Progress,
        err: BaseException,
        cost: float | None,
        source: str | None,
    ) -> None:
        record = self._log(
            ctx, messages, progress, cost, source or "none", ok=False,
            err=err,
        )
        if isinstance(err, LlmError):
            err.record = record

    def _log(
        self,
        ctx: tuple[AgentLlmSettings, str, str | None, type[BaseModel], str],
        messages: list[dict[str, Any]],
        progress: _Progress,
        cost: float | None,
        source: str,
        *,
        ok: bool,
        err: BaseException | None = None,
    ) -> LlmCallLog:
        cfg, agent, interview_id, result_type, call_id = ctx
        usage = progress.usage
        text = "".join(progress.parts)
        total = self._clock() - progress.start if progress.sent else 0.0
        record = LlmCallLog(
            ts=self._wall(),
            call_id=call_id,
            interview_id=interview_id,
            agent=agent,
            base_url=cfg.base_url,
            model=cfg.model,
            result_type=result_type.__name__,
            ttft_s=progress.ttft,
            total_s=total,
            input_tokens=usage.prompt_tokens if usage else None,
            output_tokens=usage.completion_tokens if usage else None,
            cost_usd=cost,
            cost_source=source,
            ok=ok,
            error_type=type(err).__name__ if err else None,
            error=str(err) if err else None,
            request_messages=messages,
            response_text=text if progress.sent else None,
            provider=progress.provider,
            )
        self._logger.write(record)
        return record
