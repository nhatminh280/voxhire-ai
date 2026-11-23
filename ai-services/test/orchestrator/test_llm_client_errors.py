"""LlmClient failure paths: every failed call is mapped, logged and charged."""

import json
import threading
import time

import httpx
import pytest

from app.orchestrator.adapters.mock import mock_ports
from app.contracts import (
    CandidateJoined,
    EndReason,
    InterviewState as S,
    PartSubmitted,
    PrecheckResult,
    QuizAnswered,
    Variant,
)
from app.llm.budget import Budget
from app.llm.calllog import CallLogger
from app.llm.client import LlmClient
from app.llm.errors import (
    LlmBudgetExceeded,
    LlmOutputError,
    LlmTimeout,
    LlmTransportError,
)
from app.llm.settings import LlmSettings, Price
from app.orchestrator.store.graph import Session
from test.orchestrator.factories import T0, make_request
from test.orchestrator.llm_fakes import fake_http, sse_chunks, sse_response
from test.orchestrator.test_llm_client import (
    ANSWER,
    MESSAGES,
    Reply,
    USAGE,
    agent_cfg,
    log_lines,
    make_client,
)


def answering(texts, **kw):
    return lambda request: sse_response(sse_chunks(texts, **kw))


def test_invalid_json_is_an_output_error_and_is_logged(tmp_path):
    client, _ = make_client(tmp_path, answering(["không phải JSON"]))
    with pytest.raises(LlmOutputError):
        client.call("interview", MESSAGES, Reply)
    (line,) = log_lines(tmp_path)
    assert line["ok"] is False
    assert line["error_type"] == "LlmOutputError"
    assert line["response_text"] == "không phải JSON"


@pytest.mark.parametrize(
    "text",
    [
        '```json\n{"move":"hỏi sâu","question":"Vì sao?"}\n```',
        '```json{"move":"hỏi sâu","question":"Vì sao?"}```',
        '```\n{"move":"hỏi sâu","question":"Vì sao?"}\n```',
    ],
)
def test_fenced_json_is_accepted(tmp_path, text):
    client, _ = make_client(tmp_path, answering([text], usage=USAGE))
    assert client.call("interview", MESSAGES, Reply) == Reply(
        move="hỏi sâu", question="Vì sao?"
    )


def test_wrong_shape_and_empty_answer_are_output_errors(tmp_path):
    client, _ = make_client(tmp_path, answering(['{"move":"x"}']))
    with pytest.raises(LlmOutputError, match="move"):
        client.call("interview", MESSAGES, Reply)
    client, _ = make_client(tmp_path, answering([]))
    with pytest.raises(LlmOutputError, match="empty"):
        client.call("interview", MESSAGES, Reply)


def test_cut_off_answer_is_an_output_error(tmp_path):
    client, budget = make_client(
        tmp_path,
        answering([ANSWER[:20]], usage=USAGE, finish_reason="length"),
    )
    with pytest.raises(LlmOutputError, match="max_tokens"):
        client.call("interview", MESSAGES, Reply)
    (line,) = log_lines(tmp_path)
    assert line["cost_source"] == "provider"  # usage arrived: charged as is
    assert budget.spent_usd == pytest.approx(0.00002)


def test_rate_limit_is_a_transport_error_without_internal_retry(tmp_path):
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(429, json={"error": {"message": "slow down"}})

    client, budget = make_client(tmp_path, handler)
    with pytest.raises(LlmTransportError, match="429"):
        client.call("interview", MESSAGES, Reply)
    assert len(calls) == 1
    (line,) = log_lines(tmp_path)
    assert line["ok"] is False and line["error_type"] == "LlmTransportError"
    assert line["cost_source"] == "worst_case"
    assert budget.spent_usd == pytest.approx(line["cost_usd"])
    assert budget.spent_usd > 0


def test_server_error_is_a_transport_error(tmp_path):
    client, _ = make_client(
        tmp_path, lambda request: httpx.Response(500, text="boom")
    )
    with pytest.raises(LlmTransportError, match="500"):
        client.call("interview", MESSAGES, Reply)


def test_connection_failure_is_a_transport_error(tmp_path):
    def handler(request):
        raise httpx.ConnectError("no route")

    client, _ = make_client(tmp_path, handler)
    with pytest.raises(LlmTransportError):
        client.call("interview", MESSAGES, Reply)
    (line,) = log_lines(tmp_path)
    assert line["error_type"] == "LlmTransportError"


def test_api_key_never_reaches_the_log(tmp_path):
    client, _ = make_client(
        tmp_path,
        lambda request: httpx.Response(500, text="sk-secret-key echoed"),
        env={"TEST_KEY": "sk-secret-key"},
    )
    with pytest.raises(LlmTransportError):
        client.call("interview", MESSAGES, Reply)
    text = (tmp_path / "calls.jsonl").read_text(encoding="utf-8")
    assert "sk-secret-key" not in text


def test_slow_stream_hits_the_hard_timeout(tmp_path):
    ticks = iter(range(0, 1000, 4))  # every clock read advances 4 s
    settings = LlmSettings(
        agents={"interview": agent_cfg(timeout_s=10)},
        prices={"m": Price(input_per_m=0.2, output_per_m=0.4)},
        budget_usd=5.0,
        log_path=str(tmp_path / "calls.jsonl"),
    )
    budget = Budget(5.0)
    client = LlmClient(
        settings,
        budget,
        CallLogger(tmp_path / "calls.jsonl", True),
        http_client=fake_http(answering(list("abcde"))),
        env={"TEST_KEY": "k"},
        clock=lambda: float(next(ticks)),
    )
    with pytest.raises(LlmTimeout):
        client.call("interview", MESSAGES, Reply)
    (line,) = log_lines(tmp_path)
    assert line["ok"] is False and line["error_type"] == "LlmTimeout"
    assert line["cost_source"] == "worst_case"
    assert budget.spent_usd > 0


def test_budget_exceeded_makes_no_request(tmp_path):
    calls = []
    client, _ = make_client(tmp_path, lambda r: calls.append(1))
    client._budget = Budget(0.000001)
    with pytest.raises(LlmBudgetExceeded):
        client.call("interview", MESSAGES, Reply)
    assert calls == []
    (line,) = log_lines(tmp_path)
    assert line["error_type"] == "LlmBudgetExceeded"
    assert line["cost_source"] == "none" and line["cost_usd"] is None
    assert client._budget.spent_usd == 0


def test_runner_turns_llm_errors_into_agent_failed(tmp_path):
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(500, text="boom")

    client, _ = make_client(tmp_path, handler)

    class LlmInterview:
        def next_turn(self, ctx, trigger):
            return client.call("interview", MESSAGES, Reply)

    ports = mock_ports()
    ports.interview = LlmInterview()
    s = Session.create("s-llm", make_request(), Variant.V3, ports)
    s.send(CandidateJoined(ts=T0))
    s.send(PrecheckResult(ts=T0 + 60, passed=True, consent=True))
    for i in range(8):
        s.send(QuizAnswered(ts=T0 + 70 + i, index=i, choice="A"))
    s.send(PartSubmitted(ts=T0 + 120))  # enters Q&A: the first turn fails
    assert s.ctx.state == S.failed
    assert s.ctx.end_reason == EndReason.agent_failed
    assert len(calls) == 3


def test_error_chunk_in_a_200_stream_is_a_transport_error(tmp_path):
    first = sse_chunks(["{"]).split(b"data: [DONE]")[0]
    first = first.split(b"\n\n")[0] + b"\n\n"  # only the content chunk
    body = first + b'data: {"error":{"message":"upstream","code":502}}\n\n'
    client, budget = make_client(tmp_path, lambda r: sse_response(body))
    with pytest.raises(LlmTransportError, match="502"):
        client.call("interview", MESSAGES, Reply)
    (line,) = log_lines(tmp_path)
    assert line["ok"] is False and line["error_type"] == "LlmTransportError"
    assert line["cost_source"] == "worst_case"
    assert budget.spent_usd > 0


def test_keepalive_only_stream_hits_the_watchdog(tmp_path):
    class Keepalives(httpx.SyncByteStream):
        """Like a socket: close() from another thread breaks the read."""

        def __init__(self):
            self.closed = threading.Event()

        def __iter__(self):
            while True:  # the SDK drops these comment lines silently
                time.sleep(0.01)
                if self.closed.is_set():
                    raise httpx.ReadError("closed")
                yield b": keepalive\n\n"

        def close(self):
            self.closed.set()

    def handler(request):
        return httpx.Response(
            200,
            stream=Keepalives(),
            headers={"content-type": "text/event-stream"},
        )

    settings = LlmSettings(
        agents={"interview": agent_cfg(timeout_s=0.3)},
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
        env={"TEST_KEY": "k"},
    )
    before = threading.active_count()
    started = time.monotonic()
    with pytest.raises(LlmTimeout):
        client.call("interview", MESSAGES, Reply)
    assert time.monotonic() - started < 3
    (line,) = log_lines(tmp_path)
    assert line["error_type"] == "LlmTimeout"
    assert line["cost_source"] == "worst_case"
    assert budget.spent_usd > 0
    assert threading.active_count() <= before


def test_failed_call_error_carries_the_logged_record(tmp_path):
    client, _ = make_client(tmp_path, answering(["not json"], usage=USAGE))
    with pytest.raises(LlmOutputError) as info:
        client.call("interview", MESSAGES, Reply)
    (line,) = log_lines(tmp_path)
    assert info.value.record is not None
    assert info.value.record.ok is False
    assert info.value.record.error_type == "LlmOutputError"
    assert info.value.record.cost_usd == line["cost_usd"]


class _Closable(httpx.SyncByteStream):
    """Like a socket: close() from another thread breaks the read."""

    def __init__(self, head: bytes = b"", tail: bytes = b"", run_s=None):
        self.closed = threading.Event()
        self._head, self._tail, self._run_s = head, tail, run_s

    def __iter__(self):
        if self._head:
            yield self._head
        t0 = time.monotonic()
        while self._run_s is None or time.monotonic() - t0 < self._run_s:
            time.sleep(0.01)
            if self.closed.is_set():
                raise httpx.ReadError("closed")
            yield b": keepalive\n\n"
        if self._tail:
            yield self._tail

    def close(self):
        self.closed.set()


def _stream_client(tmp_path, stream, **cfg):
    def handler(request):
        return httpx.Response(
            200, stream=stream,
            headers={"content-type": "text/event-stream"},
        )

    return make_client(
        tmp_path, handler, agents={"interview": agent_cfg(**cfg)}
    )[0]


def test_first_token_deadline_cuts_a_silent_stream(tmp_path):
    client = _stream_client(
        tmp_path, _Closable(), timeout_s=5, first_token_timeout_s=0.2
    )
    before = threading.active_count()
    started = time.monotonic()
    with pytest.raises(LlmTimeout, match="first token"):
        client.call("interview", MESSAGES, Reply)
    assert time.monotonic() - started < 1
    (line,) = log_lines(tmp_path)
    assert line["error_type"] == "LlmTimeout"
    assert "first token" in line["error"]
    assert line["cost_source"] == "worst_case"
    assert client._budget.spent_usd > 0
    assert threading.active_count() <= before


def test_first_token_deadline_covers_the_wait_for_headers(tmp_path):
    def handler(request):
        # Like a real transport: the read timeout bounds the header wait.
        limit = request.extensions["timeout"]["read"]
        time.sleep(min(1.0, limit))
        if limit < 1.0:
            raise httpx.ReadTimeout("no headers", request=request)
        return sse_response(sse_chunks([ANSWER], USAGE))

    client, budget = make_client(
        tmp_path, handler,
        agents={"interview": agent_cfg(
            timeout_s=5, first_token_timeout_s=0.2)},
    )
    started = time.monotonic()
    with pytest.raises(LlmTimeout, match="first token"):
        client.call("interview", MESSAGES, Reply)
    assert time.monotonic() - started < 0.6
    (line,) = log_lines(tmp_path)
    assert line["error_type"] == "LlmTimeout"
    assert line["cost_source"] == "worst_case"
    assert budget.spent_usd > 0


def test_first_token_deadline_spares_a_started_answer(tmp_path):
    body = sse_chunks([ANSWER], USAGE)
    first, rest = body.split(b"\n\n", 1)
    stream = _Closable(head=first + b"\n\n", tail=rest, run_s=0.4)
    client = _stream_client(
        tmp_path, stream, timeout_s=5, first_token_timeout_s=0.2
    )
    assert client.call("interview", MESSAGES, Reply) == Reply(
        move="làm rõ", question="Bạn đặt index trên cột nào?"
    )
    (line,) = log_lines(tmp_path)
    assert line["ok"] is True
    assert line["total_s"] >= 0.4


def test_total_deadline_still_applies_after_the_first_token(tmp_path):
    first = sse_chunks(["{"]).split(b"\n\n", 1)[0] + b"\n\n"
    client = _stream_client(
        tmp_path, _Closable(head=first), timeout_s=0.4,
        first_token_timeout_s=0.1,
    )
    started = time.monotonic()
    with pytest.raises(LlmTimeout) as info:
        client.call("interview", MESSAGES, Reply)
    assert "first token" not in str(info.value)
    assert time.monotonic() - started < 2


def test_every_log_line_has_a_call_id(tmp_path):
    client, _ = make_client(tmp_path, ok_handler_for_ids())
    _, record = client.call_with_record("interview", MESSAGES, Reply)
    with pytest.raises(LlmOutputError):
        bad, _ = make_client(tmp_path, answering(["nope"]))
        bad.call("interview", MESSAGES, Reply)
    client.call("interview", MESSAGES, Reply)
    lines = log_lines(tmp_path)
    ids = [line["call_id"] for line in lines]
    assert len(ids) == 3 and all(len(i) == 32 for i in ids)
    assert len(set(ids)) == 3
    assert record.call_id == ids[0]


def ok_handler_for_ids():
    return answering([ANSWER], usage=USAGE)


def test_transport_error_keeps_the_http_status(tmp_path):
    """The status code survives so the Inspector can tell a provider 429 from other failures."""

    def handler(request):
        return httpx.Response(429, json={"error": {"message": "slow down"}})

    client, _ = make_client(tmp_path, handler)
    with pytest.raises(LlmTransportError) as info:
        client.call("interview", MESSAGES, Reply)
    assert info.value.status_code == 429


def test_network_error_has_no_status_code(tmp_path):
    def handler(request):
        raise httpx.ConnectError("refused")

    client, _ = make_client(tmp_path, handler)
    with pytest.raises(LlmTransportError) as info:
        client.call("interview", MESSAGES, Reply)
    assert info.value.status_code is None


def test_provider_of_a_stalled_call_is_logged(tmp_path):
    # A chunk with no content names the provider, then the stream goes silent.
    head = json.dumps({
        "id": "x", "object": "chat.completion.chunk", "created": 0,
        "model": "m", "provider": "Friendli",
        "choices": [{"index": 0, "delta": {"role": "assistant"},
                     "finish_reason": None}],
    })
    client = _stream_client(
        tmp_path, _Closable(head=f"data: {head}\n\n".encode()),
        timeout_s=5, first_token_timeout_s=0.2,
    )
    with pytest.raises(LlmTimeout, match="first token") as info:
        client.call("interview", MESSAGES, Reply)
    assert info.value.record.provider == "Friendli"
    (line,) = log_lines(tmp_path)
    assert line["provider"] == "Friendli"


def test_http_error_logs_no_provider(tmp_path):
    client, _ = make_client(
        tmp_path, lambda request: httpx.Response(500, json={"error": "x"})
    )
    with pytest.raises(LlmTransportError) as info:
        client.call("interview", MESSAGES, Reply)
    assert info.value.record.provider is None
