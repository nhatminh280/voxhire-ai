"""Play one mock interview through a real SessionStore so a trace appears in Langfuse (needs TRACING_* in the env)."""

import asyncio
import os

os.environ.setdefault("TRACING_ENABLED", "true")
os.environ.setdefault("TRACING_PUBLIC_KEY", "pk-lf-voxhire-local")
os.environ.setdefault("TRACING_SECRET_KEY", "sk-lf-voxhire-local")

from langgraph.checkpoint.memory import MemorySaver  # noqa: E402

from app import tracing  # noqa: E402
from app.orchestrator.adapters.mock import mock_ports  # noqa: E402
from app.orchestrator.config import JobSettings  # noqa: E402
from app.orchestrator.store.sessions import SessionStore  # noqa: E402
from test.orchestrator.factories import V2_T0, FakeClock, make_spec  # noqa: E402


async def main() -> None:
    spec = make_spec()
    sid = spec.session_id
    store = SessionStore(mock_ports, MemorySaver(), FakeClock(V2_T0), report_dir="logs/orchestrator-reports",
                         jobs=JobSettings(llm_workers=2, reply_wait_s=5.0))
    await store.create_v2(spec)
    await store.send(sid, {"type": "candidate_joined", "event_id": "j-1"}, caller="worker")
    await store.send(sid, {"type": "precheck_result", "passed": True, "consent": True, "event_id": "p-1"}, caller="backend")
    await store.jobs.settle(sid)
    await store.send(sid, {"type": "tick"}, caller="worker")
    for n, text in enumerate(["em dung index cho cot tim kiem", "em chua tung dung cache"], start=1):
        await store.send(sid, {"type": "candidate_spoke", "text": text, "event_id": f"w-{n}"}, caller="worker")
        await store.jobs.settle(sid)
    tracing.flush()
    print(f"session {sid}: see it under Sessions in Langfuse")


asyncio.run(main())
