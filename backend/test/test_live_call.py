"""The human-led call (SOW-13 §5.4): the call token's grants, the notepad
shape, the bank picker's starter code, and the notepad + notes on Postgres."""

import base64
import json

import pytest
from pydantic import ValidationError

from app.api.interviews.live import notepad_out, starter_code_of
from app.common.enums import InterviewStatus
from app.databases.session import SessionLocal
from app.models.bank import Problem
from app.models.interview import Interview
from app.models.session import InterviewSession
from app.schemas.live import NotepadIn, NotesIn
from app.services import livekit_service
from app.services.auth_service import create_interviewer_token


def _claims(token: str) -> dict:
    payload = token.split(".")[1]
    payload += "=" * (-len(payload) % 4)
    return json.loads(base64.urlsafe_b64decode(payload))


def test_a_call_participant_publishes_camera_mic_and_data_only():
    claims = _claims(livekit_service.create_call_token("room-1", "candidate-s1", name="Minh"))
    grants = claims["video"]
    assert claims["sub"] == "candidate-s1" and claims["name"] == "Minh"
    assert grants["roomJoin"] is True and grants["room"] == "room-1"
    assert grants["canSubscribe"] is True and grants["canPublish"] is True
    assert sorted(grants["canPublishSources"]) == ["camera", "microphone"]
    assert grants["canPublishData"] is True
    assert grants.get("hidden") in (None, False)


def test_the_notepad_and_the_notes_are_limited_to_100_kb():
    NotepadIn(text="x" * (100 * 1024), mode="coding")
    with pytest.raises(ValidationError):
        NotepadIn(text="é" * (51 * 1024))  # 2 bytes each in UTF-8
    with pytest.raises(ValidationError):
        NotesIn(text="x" * (100 * 1024 + 1))


def test_a_stored_notepad_reads_back_or_degrades_to_its_text():
    assert notepad_out(None).model_dump() == {
        "text": "", "mode": "qa", "problem": None, "updated_at": None}
    stored = {"text": "a", "mode": "coding", "updated_at": 5.0,
              "problem": {"id": "p@1", "title": "T", "statement": "S"}}
    assert notepad_out(stored).model_dump() == stored
    assert notepad_out({"text": "kept", "mode": "whiteboard"}).model_dump()["text"] == "kept"


@pytest.mark.parametrize("starter,content,expected", [
    ({"javascript": "js()", "python": "def f(): pass"}, None, "def f(): pass"),
    ({"javascript": "js()"}, None, "js()"),
    (None, {"starter_code": {"python": "def g(): pass"}}, "def g(): pass"),
    (None, {"starter_code": "plain"}, "plain"),
    ({}, {"statement": "no code"}, ""),
])
def test_the_picker_shows_python_starter_code_first(starter, content, expected):
    problem = Problem(title="T", kind="dsa", statement="S", starter_code=starter, content=content)
    assert starter_code_of(problem) == expected


# ---------- notepad + notes on Postgres ----------


@pytest.fixture
async def call_id(app_client):
    async with SessionLocal() as db:
        case = Interview(jd_text="JD", candidate_name="Minh")
        db.add(case)
        await db.flush()
        session = InterviewSession(
            interview_id=case.id, order=2, type="technical", mode="human_led",
            status=InterviewStatus.IN_PROGRESS, room_name="interview-x",
        )
        db.add(session)
        await db.commit()
        return session.id


async def test_the_interviewer_link_saves_the_notepad_and_notes(app_client, call_id):
    iv = {"X-Interviewer-Token": create_interviewer_token(call_id, None)}
    base = f"/api/v1/sessions/{call_id}"
    saved = await app_client.put(f"{base}/notepad", headers=iv, json={
        "text": "print('hi')", "mode": "coding",
        "problem": {"id": "p@2", "title": "Two sum", "statement": "Find it."}})
    notes = await app_client.put(f"{base}/notes", headers=iv, json={"text": "Good start."})
    hr = {"Authorization": f"Bearer {app_client.hr_token}"}
    read = await app_client.get(f"{base}/notepad", headers=hr)

    assert saved.status_code == 200, saved.text
    assert notes.json() == {"text": "Good start."}
    assert read.json()["problem"]["id"] == "p@2" and read.json()["text"] == "print('hi')"
    async with SessionLocal() as db:
        row = await db.get(InterviewSession, call_id)
        assert row.notepad["mode"] == "coding" and row.interviewer_notes == "Good start."
