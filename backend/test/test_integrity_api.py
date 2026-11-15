"""Integrity events, evidence frames and recording parts (SOW-13 §5.3, P6/P7/P12).

Real Postgres (the DB suite): events are upserted by the browser's event id
on the server clock, START is logged + broadcast once, frames land in S3,
the timeline is placed on the stored candidate video, every recorder start
is its own part (the interviewer's credential forces its speaker) and the
stored files are remuxed after the response. S3 and the remux are faked.
"""

import io
import os
import time
import uuid
from unittest.mock import AsyncMock, patch

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.common.enums import InterviewStatus
from app.models.activity_log import UserActivityLog
from app.models.integrity import IntegrityEvent
from app.models.interview import Interview
from app.models.recording import SessionRecording
from app.models.session import InterviewSession
from app.services import (
    batch_stt,
    integrity_service,
    media_remux,
    recording_parts,
    recording_service,
)
from app.services.auth_service import (
    create_candidate_token,
    create_interviewer_token,
    decode_token,
)

WEBM = b"\x1a\x45\xdf\xa3"  # every webm starts with the EBML magic
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 64


class FakeS3:
    """The few boto3 calls the recording code makes, in memory."""

    def __init__(self) -> None:
        self.objects: dict[str, tuple[bytes, str]] = {}

    def put_object(self, *, Bucket, Key, Body, ContentLength, ContentType):
        data = Body if isinstance(Body, bytes) else Body.read()
        assert len(data) == ContentLength
        self.objects[Key] = (data, ContentType)

    def get_object(self, *, Bucket, Key):
        data, content_type = self.objects[Key]
        return {"Body": io.BytesIO(data), "ContentType": content_type}


@pytest_asyncio.fixture
async def maker(app_client):
    engine = create_async_engine(os.environ["TEST_DATABASE_URL"])
    yield async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    await engine.dispose()


@pytest.fixture(autouse=True)
def stt_jobs(monkeypatch):
    """batch_stt.start, recorded instead of run: its task would outlive the
    test's event loop and hold a lock the next test's drop_all waits on."""
    started: list = []
    monkeypatch.setattr(batch_stt, "start", started.append)
    return started


@pytest.fixture
def s3(monkeypatch, tmp_path):
    fake = FakeS3()
    monkeypatch.setattr(recording_service, "get_minio", lambda: fake)
    monkeypatch.setattr(media_remux, "get_minio", lambda: fake)
    monkeypatch.setattr(recording_service, "_CHUNK_TMP_DIR", str(tmp_path / "chunks"))
    monkeypatch.setattr(recording_parts, "presigned_recording_url", lambda key: f"https://s3.test/{key}")
    return fake


@pytest.fixture
def remuxed(monkeypatch):
    """The ai-services remux, faked: what it was asked to remux."""
    seen: list[str] = []

    def fake(source, filename, dest):
        seen.append(filename)
        dest.write(source.read() + b"+cues")

    monkeypatch.setattr(media_remux, "http_remux", fake)
    return seen


@pytest.fixture
def room():
    with patch("app.services.livekit_service.send_room_data", new=AsyncMock()) as send:
        yield send


async def _case(app_client, maker) -> tuple[str, str]:
    """A case in progress with a second (human-led) session: (case id, 2nd session id)."""
    owner = uuid.UUID(decode_token(app_client.hr_token))
    async with maker() as db:
        iv = Interview(jd_text="JD", candidate_name="Ana Tran", position="Backend",
                       created_by=owner)
        iv.status = InterviewStatus.IN_PROGRESS
        iv.room_name = "room-1"
        second = InterviewSession(order=2, type="screening", mode="human_led",
                                  status=InterviewStatus.IN_PROGRESS, room_name="room-2")
        iv.sessions.append(second)
        db.add(iv)
        await db.commit()
        return str(iv.id), str(second.id)


def _hr(app_client) -> dict:
    return {"Authorization": f"Bearer {app_client.hr_token}"}


async def _rows(maker, model, **where):
    async with maker() as db:
        query = select(model)
        for name, value in where.items():
            query = query.where(getattr(model, name) == value)
        return (await db.scalars(query)).all()


# ── proctor events: START / END on the server clock ──────────────────────────

async def test_a_start_is_stored_on_the_server_clock_logged_and_broadcast_once(
    app_client, maker, room
):
    iid, sid = await _case(app_client, maker)
    eid = str(uuid.uuid4())
    now_ms = time.time() * 1000
    skew_ms = -30_000  # the browser clock is 30 s behind
    start = {"kind": "gaze_away", "severity": "high", "detail": "looked away",
             "event_id": eid, "started_ts": now_ms + skew_ms - 4000,
             "ts": now_ms + skew_ms, "client_now": now_ms + skew_ms}
    resp = await app_client.post(f"/api/v1/sessions/{sid}/proctor-event", json=start)
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"ok": True, "event_id": eid, "notified": True}

    browser_now = time.time() * 1000 + skew_ms  # it ends now
    end = {**start, "ended_ts": browser_now, "detail": "looked away for 4 s",
           "client_now": browser_now}
    resp = await app_client.post(f"/api/v1/sessions/{sid}/proctor-event", json=end)
    assert resp.status_code == 200, resp.text
    assert resp.json()["notified"] is False

    [ev] = await _rows(maker, IntegrityEvent, session_id=uuid.UUID(sid))
    assert str(ev.id) == eid and str(ev.interview_id) == iid
    assert ev.started_at == pytest.approx(now_ms / 1000 - 4, abs=1)  # condition start, server clock
    assert ev.ended_at == pytest.approx(time.time(), abs=1)
    assert (ev.kind, ev.severity, ev.detail) == ("gaze_away", "high", "looked away for 4 s")

    [log] = await _rows(maker, UserActivityLog, event_type="proctor_violation")
    assert (str(log.interview_id), str(log.session_id)) == (iid, sid)
    assert log.event_data["event_id"] == eid
    assert room.await_count == 1  # the END is not broadcast
    name, payload = room.await_args.args
    assert name == "room-2" and payload["type"] == "proctor:violation"


async def test_an_old_client_report_still_works(app_client, maker, room):
    iid, _ = await _case(app_client, maker)
    ts = time.time() - 10  # epoch SECONDS, no event id, no client clock
    resp = await app_client.post(f"/api/v1/interviews/{iid}/proctor-event",
                                 json={"kind": "tab_switch", "severity": "high", "ts": ts})
    assert resp.status_code == 200, resp.text
    [ev] = await _rows(maker, IntegrityEvent, session_id=uuid.UUID(iid))
    assert ev.started_at == pytest.approx(ts, abs=0.01) and ev.ended_at is None
    assert room.await_count == 1


async def test_an_event_id_of_another_session_is_refused(app_client, maker, room):
    iid, sid = await _case(app_client, maker)
    body = {"kind": "key_shortcut", "event_id": str(uuid.uuid4()), "detail": "F12"}
    assert (await app_client.post(f"/api/v1/sessions/{iid}/proctor-event", json=body)).status_code == 200
    resp = await app_client.post(f"/api/v1/sessions/{sid}/proctor-event", json=body)
    assert resp.status_code == 409


async def test_the_new_kinds_and_severities_are_accepted(app_client, maker, room):
    iid, _ = await _case(app_client, maker)
    for body in ({"kind": "device_change", "severity": "medium", "detail": "added: camera (USB)"},
                 {"kind": "key_shortcut", "severity": "low", "detail": "devtools (F12)"}):
        resp = await app_client.post(f"/api/v1/sessions/{iid}/proctor-event", json=body)
        assert resp.status_code == 200, resp.text
    resp = await app_client.post(f"/api/v1/sessions/{iid}/proctor-event", json={"kind": "made_up"})
    assert resp.status_code == 422


# ── summary: context rows are not occurrences ───────────────────────────────

async def test_the_inventory_and_capability_notices_are_not_counted(app_client, maker, room):
    iid, _ = await _case(app_client, maker)
    for body in (
        {"kind": "device_change", "severity": "low", "detail": "initial: 1 camera, 1 microphone"},
        {"kind": "detection_unsupported", "severity": "info", "detail": "usb"},
        {"kind": "tab_switch", "severity": "high", "detail": "left the page"},
        {"kind": "device_change", "severity": "medium", "detail": "added: microphone (AirPods)"},
    ):
        assert (await app_client.post(f"/api/v1/sessions/{iid}/proctor-event", json=body)).status_code == 200
    async with maker() as db:
        summary = await integrity_service.summary(db, uuid.UUID(iid))
        by_case = await integrity_service.counts_by_case(db, [uuid.UUID(iid)])
        timeline = await integrity_service.events(db, uuid.UUID(iid))
    assert summary == {"total": 2, "counts": {"tab_switch": 1, "device_change": 1},
                       "unsupported": ["usb"], "devices": "1 camera, 1 microphone"}
    assert by_case == {uuid.UUID(iid): {"tab_switch": 1, "device_change": 1}}
    assert [e["kind"] for e in timeline] == ["tab_switch", "device_change"]


# ── frames ───────────────────────────────────────────────────────────────────

async def _event(app_client, sid: str, kind: str = "phone_detected") -> str:
    eid = str(uuid.uuid4())
    body = {"kind": kind, "severity": "high", "event_id": eid,
            "started_ts": time.time() * 1000, "client_now": time.time() * 1000}
    resp = await app_client.post(f"/api/v1/sessions/{sid}/proctor-event", json=body)
    assert resp.status_code == 200, resp.text
    return eid


def _frames(n: int, data: bytes = JPEG) -> list:
    return [("frames", (f"{i}.jpg", data, "image/jpeg")) for i in range(n)]


async def test_seven_frames_are_stored_with_their_offsets(app_client, maker, room, s3):
    _, sid = await _case(app_client, maker)
    eid = await _event(app_client, sid)
    offsets = [-3000, -2000, -1000, 0, 1000, 2000, 3000]
    resp = await app_client.post(
        f"/api/v1/sessions/{sid}/integrity-events/{eid}/frames",
        files=_frames(7), data={"offsets": str(offsets)},
    )
    assert resp.status_code == 200, resp.text
    keys = [f"{sid}/integrity/{eid}/{i}.jpg" for i in range(7)]
    assert [f["key"] for f in resp.json()["frames"]] == keys
    assert all(s3.objects[k] == (JPEG, "image/jpeg") for k in keys)
    [ev] = await _rows(maker, IntegrityEvent, id=uuid.UUID(eid))
    assert [f["offset_ms"] for f in ev.frames] == offsets


@pytest.mark.parametrize(("files", "offsets", "code"), [
    (_frames(9), list(range(9)), 422),            # more than 8
    (_frames(2), [0], 422),                       # one offset per frame
    (_frames(1, b"GIF89a" + b"\0" * 20), [0], 415),  # not JPEG / PNG / WebP
    (_frames(1, JPEG + b"\0" * 300 * 1024), [0], 413),  # over 300 KB
])
async def test_bad_frames_are_refused(app_client, maker, room, s3, files, offsets, code):
    _, sid = await _case(app_client, maker)
    eid = await _event(app_client, sid)
    resp = await app_client.post(
        f"/api/v1/sessions/{sid}/integrity-events/{eid}/frames",
        files=files, data={"offsets": str(offsets)},
    )
    assert resp.status_code == code, resp.text
    assert not s3.objects


async def test_frames_of_another_sessions_event_are_404(app_client, maker, room, s3):
    iid, sid = await _case(app_client, maker)
    eid = await _event(app_client, iid)
    resp = await app_client.post(
        f"/api/v1/sessions/{sid}/integrity-events/{eid}/frames",
        files=_frames(1), data={"offsets": "[0]"},
    )
    assert resp.status_code == 404


# ── recording parts ──────────────────────────────────────────────────────────

def _part(rid: str, **extra) -> dict:
    return {"recording_id": rid, "started_at": str(time.time() - 60),
            "client_now": str(time.time()), **extra}


def _blob(data: bytes, name: str = "chunk.webm", ct: str = "video/webm") -> dict:
    return {"file": (name, data, ct)}


async def test_a_part_is_chunks_plus_the_last_blob_and_is_remuxed(
    app_client, maker, s3, remuxed, stt_jobs
):
    iid, _ = await _case(app_client, maker)
    cand = {"X-Candidate-Token": create_candidate_token(iid, None)}
    rid = str(uuid.uuid4())
    chunk = await app_client.post(f"/api/v1/sessions/{iid}/recording/chunk", headers=cand,
                                  data=_part(rid), files=_blob(WEBM + b"chunk-1"))
    assert chunk.status_code == 200, chunk.text
    assert chunk.json() == {"ok": True, "bytes": len(WEBM) + 7, "recording_id": rid}
    final = await app_client.post(f"/api/v1/sessions/{iid}/recording", headers=cand,
                                  data=_part(rid), files=_blob(b"-tail", "recording.webm"))
    assert final.status_code == 200, final.text
    key = f"{iid}/rec/{rid}.webm"
    assert final.json()["object_key"] == key
    # stored, then replaced by the remuxed copy (after the response)
    assert s3.objects[key] == (WEBM + b"chunk-1-tail+cues", "video/webm")
    assert remuxed == [f"{rid}.webm"]

    [rec] = await _rows(maker, SessionRecording, id=uuid.UUID(rid))
    assert (rec.kind, rec.speaker, rec.status, rec.key) == ("video", "candidate", "ready", key)
    assert rec.display_name == "Ana Tran" and rec.size_bytes == len(WEBM) + 12
    assert rec.started_at == pytest.approx(time.time() - 60, abs=5)
    assert rec.ended_at == pytest.approx(time.time(), abs=5)
    # the first candidate video part is also the session's single recording
    [first] = await _rows(maker, InterviewSession, id=uuid.UUID(iid))
    assert (first.recording_url, first.recording_started_at) == (key, rec.started_at)
    assert stt_jobs == [uuid.UUID(iid)]  # lost answer transcripts come from it (task 3.15)

    again = await app_client.post(f"/api/v1/sessions/{iid}/recording", headers=cand,
                                  data=_part(rid), files=_blob(b"x", "recording.webm"))
    assert again.status_code == 409  # a stored part is never overwritten


async def test_the_interviewer_link_records_its_own_audio_part(
    app_client, maker, s3, remuxed, stt_jobs
):
    _, sid = await _case(app_client, maker)
    iv = {"X-Interviewer-Token": create_interviewer_token(sid, None)}
    rid = str(uuid.uuid4())
    resp = await app_client.post(
        f"/api/v1/sessions/{sid}/recording", headers=iv,
        data=_part(rid, kind="audio", speaker="candidate", display_name="Binh",
                   identity="iv-1a2b3c4d"),
        files=_blob(WEBM + b"mic", "mic.webm", "audio/webm"),
    )
    assert resp.status_code == 200, resp.text
    [rec] = await _rows(maker, SessionRecording, id=uuid.UUID(rid))
    assert (rec.kind, rec.speaker, rec.display_name, rec.identity) == (
        "audio", "interviewer", "Binh", "iv-1a2b3c4d")
    assert s3.objects[rec.key][1] == "audio/webm"
    [second] = await _rows(maker, InterviewSession, id=uuid.UUID(sid))
    assert second.recording_url is None  # only the candidate's video is the single file
    assert stt_jobs == []

    legacy = await app_client.post(f"/api/v1/sessions/{sid}/recording", headers=iv,
                                   files=_blob(WEBM, "recording.webm"))
    assert legacy.status_code == 422  # the interviewer only uploads parts
    other = {"X-Interviewer-Token": create_interviewer_token(uuid.uuid4(), None)}
    resp = await app_client.post(f"/api/v1/sessions/{sid}/recording/chunk", headers=other,
                                 data=_part(str(uuid.uuid4())), files=_blob(WEBM))
    assert resp.status_code == 403


async def test_a_dead_pages_part_is_stored_when_the_next_one_finishes(
    app_client, maker, s3, remuxed
):
    iid, _ = await _case(app_client, maker)
    hr = _hr(app_client)
    dead, rejoin = str(uuid.uuid4()), str(uuid.uuid4())
    await app_client.post(f"/api/v1/sessions/{iid}/recording/chunk", headers=hr,
                          data=_part(dead, started_at=str(time.time() - 900)),
                          files=_blob(WEBM + b"before the crash"))
    last_chunk = time.time() - 600
    os.utime(recording_service.part_chunk_path(uuid.UUID(dead)), (last_chunk, last_chunk))

    resp = await app_client.post(f"/api/v1/sessions/{iid}/recording", headers=hr,
                                 data=_part(rejoin), files=_blob(WEBM + b"after", "r.webm"))
    assert resp.status_code == 200, resp.text
    parts = {p["id"]: p for p in (await app_client.get(f"/api/v1/sessions/{iid}/recordings")).json()}
    assert parts[dead]["status"] == parts[rejoin]["status"] == "ready"
    assert parts[dead]["ended_at"] == pytest.approx(last_chunk, abs=1)
    assert parts[dead]["url"] == f"https://s3.test/{iid}/rec/{dead}.webm"
    assert sorted(remuxed) == sorted([f"{dead}.webm", f"{rejoin}.webm"])
    [first] = await _rows(maker, InterviewSession, id=uuid.UUID(iid))
    assert first.recording_url == f"{iid}/rec/{dead}.webm"  # the earlier part


# ── the timeline on the video ────────────────────────────────────────────────

async def test_the_timeline_jumps_into_the_part_that_covers_the_event(
    app_client, maker, room, s3, remuxed
):
    iid, _ = await _case(app_client, maker)
    rid = str(uuid.uuid4())
    started = time.time() - 120  # the recorder started 2 minutes ago
    resp = await app_client.post(
        f"/api/v1/sessions/{iid}/recording", headers=_hr(app_client),
        data={"recording_id": rid, "started_at": str(started), "client_now": str(time.time())},
        files=_blob(WEBM + b"video", "recording.webm"),
    )
    assert resp.status_code == 200, resp.text
    eid = str(uuid.uuid4())
    at_ms = (started + 60) * 1000  # one minute into the video
    await app_client.post(f"/api/v1/sessions/{iid}/proctor-event", json={
        "kind": "multiple_faces", "severity": "high", "event_id": eid,
        "started_ts": at_ms, "client_now": time.time() * 1000})
    await app_client.post(f"/api/v1/sessions/{iid}/integrity-events/{eid}/frames",
                          files=_frames(1), data={"offsets": "[-3000]"})

    body = (await app_client.get(f"/api/v1/sessions/{iid}/integrity",
                                 headers=_hr(app_client))).json()
    assert (body["total"], body["counts"]) == (1, {"multiple_faces": 1})
    [ev] = body["events"]
    assert ev["recording_id"] == rid and ev["seek_s"] == pytest.approx(55, abs=1)
    assert ev["frames"] == [{"key": f"{iid}/integrity/{eid}/0.jpg", "offset_ms": -3000,
                             "url": f"https://s3.test/{iid}/integrity/{eid}/0.jpg"}]

    iv = {"X-Interviewer-Token": create_interviewer_token(iid, None)}
    assert (await app_client.get(f"/api/v1/sessions/{iid}/integrity", headers=iv)).status_code == 200
