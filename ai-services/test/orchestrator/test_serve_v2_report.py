"""``GET /sessions/{id}/report`` and ``GET /sessions/{id}/evidence``, HR's review over HTTP, and the webhook order through
the store (plan đợt 3 Task 7; spec 8.2, 5.1, 5.3). A fake clock and the mock grader: no LLM, no real sleeps.
"""

import asyncio

import httpx
import pytest

from app.contracts import ProctorCheckpoint
from app.orchestrator.adapters.mock.inspector import MockInspector
from app.orchestrator.api.auth import ServiceKeys
from app.orchestrator.background.grading import GraderLoop
from app.orchestrator.serve import build_app
from test.orchestrator.factories import V2_T0, FakeClock, make_spec
from test.orchestrator.test_grading_queue import SETTINGS, WAIT_S, ctx_of, grading_job, oa_store

KEYS = ServiceKeys(backend="be-secret", worker="wk-secret")
HB = {"X-Contract-Version": "2.0", "X-Service-Key": "be-secret"}
HW = {"X-Contract-Version": "2.0", "X-Service-Key": "wk-secret"}
HR = {"kind": "hr", "id": "u1", "name": "Lan"}
SID = "s-oa-0"
NAME = "Nguyen Van A"  # the candidate in ``make_spec``


def _client(store) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=build_app(store, contract="v2", keys=KEYS)),
                             base_url="http://orch")


def _mark(n: int, kind: str = "tab_switch", start: float = 10.0) -> dict:
    return ProctorCheckpoint(checkpoint_id=f"{SID}:{n}", kind=kind, start_ts=V2_T0 + start, end_ts=V2_T0 + start + 3,
                             start_s=start, end_s=start + 3, note="n", session_id=SID).model_dump(mode="json")


async def _grade(store, clock) -> None:
    loop = GraderLoop(store.grading, store, MockInspector, SETTINGS, clock=clock)
    assert await loop.run_once() == 1
    await asyncio.wait_for(loop.settle(), WAIT_S)


def _wire(store) -> list[tuple[int, str, dict]]:
    """The queued webhooks of the session, in ``seq`` order: ``(seq, type, data)``."""
    rows = sorted((seq, row) for (s, seq), row in store.webhook_outbox._rows.items() if s == SID)
    return [(seq, row.type, row.body["data"]) for seq, row in rows]


async def test_report_is_404_with_the_grading_state_until_the_first_report(tmp_path):
    clock = FakeClock(V2_T0)
    store, (sid,) = await oa_store(tmp_path, 1, clock)  # evaluating, its job queued
    async with _client(store) as c:
        r = await c.get(f"/sessions/{sid}/report", headers=HB)
        assert r.status_code == 404 and r.json() == {"detail": {"reason": "report_not_ready", "grading": "queued"}}
        await _grade(store, clock)
        r = await c.get(f"/sessions/{sid}/report", headers=HB)
        assert r.status_code == 200
        report = r.json()
        assert report == (await ctx_of(store, sid)).report_v2.model_dump(mode="json")
        assert report["session_id"] == sid and report["report_type"] == "oa" and report["evidence_version"] == 1
        assert [k["key"] for k in report["criteria"]][:2] == ["technical_depth", "domain_knowledge"]
        assert report["grader"] == {"model": "unknown", "prompt_version": "unknown", "source": "mock-inspector"}
        assert report["data_use_consent"] is False and report["integrity"]["affects_score"] is False
        assert report["integrity"]["review"] == "done"  # no marks


async def test_report_state_is_none_before_grading_and_failed_after_a_failed_grading(tmp_path):
    clock = FakeClock(V2_T0)
    store, (sid,) = await oa_store(tmp_path, 1, clock)
    spec = make_spec("screening", session_id="s-early")
    await store.create_v2(spec)
    async with _client(store) as c:
        early = await c.get("/sessions/s-early/report", headers=HB)
        assert early.status_code == 404 and early.json()["detail"] == {"reason": "report_not_ready", "grading": None}
        job = grading_job(await ctx_of(store, sid))
        await store.send(sid, {"type": "evaluation_failed", "job_id": job.job_id, "evidence_version": 1,
                               "error": "timeout"}, caller="job")
        failed = await c.get(f"/sessions/{sid}/report", headers=HB)
        assert failed.status_code == 404 and failed.json()["detail"] == {"reason": "report_not_ready",
                                                                         "grading": "failed"}
        gone = await c.get("/sessions/nope/report", headers=HB)
        assert gone.status_code == 404 and isinstance(gone.json()["detail"], str)  # an unknown session, not "not ready"


async def test_evidence_is_the_latest_pack_without_identity_or_consent_flag(tmp_path):
    clock = FakeClock(V2_T0)
    store, (sid,) = await oa_store(tmp_path, 1, clock)
    async with _client(store) as c:
        early = await c.get("/sessions/s-none/evidence", headers=HB)
        assert early.status_code == 404
        r = await c.get(f"/sessions/{sid}/evidence", headers=HB)
        assert r.status_code == 200 and r.json()["evidence_version"] == 1 and r.json()["session_id"] == sid
        assert NAME not in r.text and "data_use_consent" not in r.text
        await _grade(store, clock)
        await store.send(sid, {"type": "hr_decision", "choice": "rescore", "actor": "hr:u1"}, caller="backend")
        assert (await c.get(f"/sessions/{sid}/evidence", headers=HB)).json()["evidence_version"] == 2  # the latest
    await store.create_v2(make_spec("screening", session_id="s-new"))
    async with _client(store) as c:
        r = await c.get("/sessions/s-new/evidence", headers=HB)
        assert r.status_code == 404 and r.json()["detail"] == {"reason": "evidence_not_ready", "grading": None}


async def test_report_and_evidence_are_backend_only(tmp_path):
    clock = FakeClock(V2_T0)
    store, (sid,) = await oa_store(tmp_path, 1, clock)
    await _grade(store, clock)
    async with _client(store) as c:
        for route in ("report", "evidence"):
            url = f"/sessions/{sid}/{route}"
            assert (await c.get(url, headers=HW)).status_code == 403  # the worker never reads what quotes the candidate
            assert (await c.get(url, headers={"X-Service-Key": "be-secret"})).status_code == 400
            assert (await c.get(url, headers={"X-Contract-Version": "2.0", "X-Service-Key": "x"})).status_code == 401
            assert (await c.get(url, headers=HB)).status_code == 200


async def test_review_over_http_by_checkpoint_id_and_a_late_mark(tmp_path):
    clock = FakeClock(V2_T0)
    store, (sid,) = await oa_store(tmp_path, 1, clock)
    async with _client(store) as c:
        marks = {"type": "proctor_checkpoints", "event_id": "m1", "checkpoints": [_mark(1), _mark(2, "gaze_away", 30.0)]}
        assert (await c.post(f"/sessions/{sid}/events", json=marks, headers=HW)).status_code == 200
        review = {"type": "review_submitted", "event_id": "r0", "actor": HR,
                  "decisions": [{"checkpoint_id": f"{sid}:1", "decision": "confirmed"}]}
        early = await c.post(f"/sessions/{sid}/events", json=review, headers=HB)
        assert early.status_code == 200 and early.json()["rejected"]  # evaluating: no report yet
        await _grade(store, clock)
        first = await c.post(f"/sessions/{sid}/events", json={**review, "event_id": "r1"}, headers=HB)
        assert first.status_code == 200 and first.json()["rejected"] == []
        part = (await c.get(f"/sessions/{sid}/report", headers=HB)).json()["integrity"]
        assert (part["review"], part["reviewed_by"]) == ("pending", "hr:u1")
        assert [m["decision"] for m in part["checkpoints"]] == ["confirmed", None]
        rest = {**review, "event_id": "r2", "decisions": [{"checkpoint_id": f"{sid}:2", "decision": "dismissed"},
                                                          {"checkpoint_id": "x:9", "decision": "dismissed"}]}
        second = await c.post(f"/sessions/{sid}/events", json=rest, headers=HB)
        assert second.json()["rejected"] == ["review_submitted: 1 checkpoint_id not in the report"]  # a count, no id
        part = (await c.get(f"/sessions/{sid}/report", headers=HB)).json()["integrity"]
        assert part["review"] == "done" and [m["decision"] for m in part["checkpoints"]] == ["confirmed", "dismissed"]
        late = {"type": "proctor_checkpoints", "event_id": "m2", "checkpoints": [_mark(3, "tab_switch", 90.0)]}
        assert (await c.post(f"/sessions/{sid}/events", json=late, headers=HW)).status_code == 200
        part = (await c.get(f"/sessions/{sid}/report", headers=HB)).json()["integrity"]
        assert part["review"] == "pending" and part["counts"] == {"tab_switch": 2, "gaze_away": 1}
        bad = await c.post(f"/sessions/{sid}/events", json={**review, "event_id": "r3", "decisions": []}, headers=HB)
        assert bad.status_code == 422  # neither a v1 review nor v2 decisions
        no_actor = {k: v for k, v in review.items() if k != "actor"}
        assert (await c.post(f"/sessions/{sid}/events", json={**no_actor, "event_id": "r4"}, headers=HB)).status_code == 422
        cop = {**review, "event_id": "r5", "actor": {**HR, "kind": "interviewer"}}
        assert (await c.post(f"/sessions/{sid}/events", json=cop, headers=HB)).status_code == 403


async def test_webhook_order_first_report_review_late_mark_and_rescore(tmp_path):
    clock = FakeClock(V2_T0)
    store, (sid,) = await oa_store(tmp_path, 1, clock)
    await store.send(sid, {"type": "proctor_checkpoints", "checkpoints": [_mark(1)]}, caller="worker")
    await _grade(store, clock)
    await store.send(sid, {"type": "review_submitted", "actor": "hr:u1",
                           "decisions": [{"checkpoint_id": f"{sid}:1", "decision": "dismissed"}]}, caller="backend")
    await store.send(sid, {"type": "proctor_checkpoints", "checkpoints": [_mark(2, "gaze_away", 40.0)]}, caller="worker")
    await store.send(sid, {"type": "hr_decision", "choice": "rescore", "actor": "hr:u1"}, caller="backend")
    await _grade(store, clock)
    wire = _wire(store)
    names = [(t, d.get("cause")) for _, t, d in wire]
    assert [n for n in names if n[0].startswith("report.") or n[0] == "session.transcript_ready"] == [
        ("session.transcript_ready", None), ("report.ready", None), ("report.updated", "review"),
        ("report.updated", "checkpoint_late"), ("report.updated", "rescore")]
    assert [n for n in names if n[0] == "session.checkpoint"] == [("session.checkpoint", None)] * 2
    late = names.index(("report.updated", "checkpoint_late"))
    assert names[late - 1] == ("session.checkpoint", None)  # the mark's own message goes first (F14)
    assert [s for s, _, _ in wire] == list(range(1, len(wire) + 1))  # one stream, no gap
    transcript = next(d for _, t, d in wire if t == "session.transcript_ready")
    assert transcript["transcript_source"] == "live" and isinstance(transcript["transcript"], list)
    ready = next(d for _, t, d in wire if t == "report.ready")
    assert ready["evidence_version"] == 1 and ready["report"]["integrity"]["review"] == "pending"
    rescore = [d for _, t, d in wire if t == "report.updated" and d["cause"] == "rescore"][0]
    assert rescore["report"]["evidence_version"] == 2 and rescore["report"]["integrity"]["review"] == "pending"
