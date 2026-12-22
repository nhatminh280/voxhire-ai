"""Tracing of LLM calls and Orchestrator events (app/tracing.py): what is recorded, and what never is."""

import json

import pytest
from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult

from app import tracing
from app.contracts import LlmCallLog
from app.llm.calllog import CallLogger


class _Memory(SpanExporter):
    def __init__(self):
        self.spans = []

    def export(self, spans):
        self.spans.extend(spans)
        return SpanExportResult.SUCCESS

    def shutdown(self):
        pass


@pytest.fixture
def mem():
    tracing.reset()
    exporter = _Memory()
    assert tracing.configure(exporter) is True
    yield exporter
    tracing.reset()


def _entry(**kw):
    base = dict(ts=1000.0, interview_id="iv-1", agent="interview", base_url="https://x.test/v1", model="gen-m",
                result_type="Turn", ttft_s=0.5, total_s=2.0, input_tokens=100, output_tokens=20, cost_usd=0.0003,
                cost_source="price_table", ok=True, error_type=None, error=None,
                request_messages=[{"role": "user", "content": "CV của Nguyễn Văn A"}], response_text="câu trả lời",
                call_id="c1", provider=None)
    base.update(kw)
    return LlmCallLog(**base)


def test_disabled_by_default_is_a_noop():
    tracing.reset()
    tracing.record_llm_call(_entry())  # not configured, TRACING_ENABLED unset: nothing happens, nothing raises
    tracing.record_event("iv-1", {"type": "tick"}, "worker", 1.0, 2.0)


def test_llm_call_becomes_a_generation(mem):
    tracing.record_llm_call(_entry())
    (span,) = mem.spans
    a = span.attributes
    assert span.name == "interview"
    assert a["langfuse.observation.type"] == "generation"
    assert a["langfuse.observation.model.name"] == "gen-m"
    assert json.loads(a["langfuse.observation.usage_details"]) == {"input": 100, "output": 20}
    assert json.loads(a["langfuse.observation.cost_details"]) == {"total": 0.0003}
    assert a["langfuse.session.id"] == "iv-1"
    assert a["langfuse.observation.metadata.agent"] == "interview"
    assert (span.end_time - span.start_time) / 1e9 == pytest.approx(2.0)


def test_failed_call_is_an_error(mem):
    tracing.record_llm_call(_entry(ok=False, error_type="LlmTimeout", error="x"))
    (span,) = mem.spans
    assert span.attributes["langfuse.observation.level"] == "ERROR"
    assert span.status.status_code.name == "ERROR"


def test_calls_of_one_interview_share_a_trace_and_others_do_not(mem):
    tracing.record_llm_call(_entry())
    tracing.record_llm_call(_entry(agent="guard"))
    tracing.record_llm_call(_entry(interview_id="iv-2"))
    a, b, c = mem.spans
    assert a.context.trace_id == b.context.trace_id != c.context.trace_id


def test_call_without_interview_is_not_traced(mem):
    tracing.record_llm_call(_entry(interview_id=None))
    assert mem.spans == []


def test_content_follows_the_call_log_privacy(mem, tmp_path):
    # CallLogger drops prompt and answer when log_content is off, and tracing receives the same stripped entry
    CallLogger(tmp_path / "log.jsonl", log_content=False).write(_entry())
    CallLogger(tmp_path / "log2.jsonl", log_content=True).write(_entry())
    off, on = mem.spans
    assert "langfuse.observation.input" not in off.attributes
    assert "langfuse.observation.output" not in off.attributes
    assert "Nguyễn Văn A" in on.attributes["langfuse.observation.input"]


class _View:
    state = "in_qa"
    actions = [{"say": "Xin chào anh Nguyễn Văn A"}, {"end": True}]
    rejected: list[str] = []
    duplicate = False
    queued = 0


def test_event_records_kinds_never_text(mem):
    event = {"type": "agent_turn", "job_id": "j1", "text": "Xin chào anh Nguyễn Văn A", "event_id": "e1"}
    tracing.record_event("iv-1", event, "job", 10.0, 10.5, view=_View())
    (span,) = mem.spans
    a = span.attributes
    assert span.name == "event:agent_turn"
    assert a["langfuse.observation.metadata.event"] == "agent_turn"
    assert a["langfuse.observation.metadata.job_id"] == "j1"
    assert a["langfuse.observation.metadata.state"] == "in_qa"
    assert json.loads(a["langfuse.observation.metadata.actions"]) == ["say", "end"]
    assert "Nguyễn" not in json.dumps(dict(a), ensure_ascii=False)


def test_rejected_event_is_a_warning(mem):
    view = _View()
    view.rejected = ["stale job"]
    tracing.record_event("iv-1", {"type": "agent_turn", "job_id": "j9"}, "job", 1.0, 2.0, view=view)
    (span,) = mem.spans
    assert span.attributes["langfuse.observation.level"] == "WARNING"
    assert span.attributes["langfuse.observation.status_message"] == "stale job"


def test_failed_send_is_an_error_and_exporter_failure_never_raises(mem):
    tracing.record_event("iv-1", {"type": "tick"}, None, 1.0, 2.0, error="RuntimeError")
    assert mem.spans[0].status.status_code.name == "ERROR"

    class _Boom:
        def start_span(self, *a, **k):
            raise RuntimeError("exporter down")

    tracing._tracer = _Boom()
    tracing.record_llm_call(_entry())  # must not raise
    tracing.record_event("iv-1", {"type": "tick"}, None, 1.0, 2.0)


# ---- through a real SessionStore: what the agent's job sends back to the Orchestrator is traced -------------------

async def test_store_traces_worker_backend_and_agent_job_events(mem, tmp_path):
    from langgraph.checkpoint.memory import MemorySaver

    from app.orchestrator.adapters.mock import mock_ports
    from app.orchestrator.config import JobSettings
    from app.orchestrator.store.sessions import SessionStore
    from test.orchestrator.factories import V2_T0, FakeClock, make_spec

    spec = make_spec()
    sid = spec.session_id
    store = SessionStore(mock_ports, MemorySaver(), FakeClock(V2_T0), report_dir=tmp_path,
                         jobs=JobSettings(llm_workers=2, reply_wait_s=5.0))
    await store.create_v2(spec)
    await store.send(sid, {"type": "candidate_joined", "event_id": "j-1"}, caller="worker")
    await store.send(sid, {"type": "precheck_result", "passed": True, "consent": True, "event_id": "p-1"},
                     caller="backend")
    await store.jobs.settle(sid)
    await store.send(sid, {"type": "tick"}, caller="worker")
    await store.send(sid, {"type": "candidate_spoke", "text": "em dung index bi-tree", "event_id": "w-1"},
                     caller="worker")
    await store.jobs.settle(sid)
    tracing.flush()

    events = [s for s in mem.spans if s.name.startswith("event:")]
    by_type = {s.name: s for s in events}
    assert {"event:candidate_joined", "event:precheck_result", "event:tick", "event:candidate_spoke"} <= set(by_type)
    assert by_type["event:candidate_joined"].attributes["langfuse.observation.metadata.caller"] == "worker"
    assert by_type["event:precheck_result"].attributes["langfuse.observation.metadata.caller"] == "backend"
    jobs = [s for s in events if s.attributes.get("langfuse.observation.metadata.caller") == "job"]
    assert jobs, "the result of an agent job comes back as an event and is traced"
    assert all(s.attributes.get("langfuse.observation.metadata.job_id") for s in jobs)
    assert len({s.context.trace_id for s in events}) == 1  # one interview, one trace
    assert "bi-tree" not in json.dumps([dict(s.attributes) for s in mem.spans], ensure_ascii=False)
