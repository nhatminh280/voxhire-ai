import io

import pytest

from app.services import livekit_service

CV_BYTES = (
    b"Nguyen Van A\n"
    b"a.nguyen@example.com\n"
    b"+84 912 345 678\n\n"
    b"Skills\nPython, FastAPI, PostgreSQL\n\n"
    b"Experience\nBackend Engineer at FooCorp\n"
)


def _cv_file():
    return {"cv_file": ("cv.txt", io.BytesIO(CV_BYTES), "text/plain")}


def _form():
    return {
        "jd_text": "We need a Python/FastAPI backend engineer.",
        "position": "Backend Engineer",
        "special_requirements": "Focus on system design.",
    }


async def test_health(app_client):
    resp = await app_client.get("/api/v1/health")
    assert resp.status_code == 200
    assert resp.json()["status"] == "ok"


async def test_generate_link_full_flow(app_client):
    resp = await app_client.post(
        "/api/v1/interviews/generate-link", data=_form(), files=_cv_file()
    )
    assert resp.status_code == 201, resp.text
    body = resp.json()

    assert body["status"] == "scheduled"
    assert body["meeting_url"].endswith(f"/interview/{body['interview_id']}")
    assert body["room_name"] == f"interview-{body['interview_id']}"
    assert body["scheduled_at"]
    assert body["plan"]["interview_brief"]
    assert body["plan"]["evaluation_brief"]
    assert body["plan"]["assignment_brief"]
    # CV extraction surfaced fields
    assert body["cv_fields"]["email"] == "a.nguyen@example.com"
    assert "Python" in body["cv_fields"]["skills"]


async def test_generate_link_rejects_empty_cv(app_client):
    files = {"cv_file": ("empty.txt", io.BytesIO(b""), "text/plain")}
    resp = await app_client.post(
        "/api/v1/interviews/generate-link", data=_form(), files=files
    )
    assert resp.status_code == 400


async def test_get_interview_and_list(app_client):
    create = await app_client.post(
        "/api/v1/interviews/generate-link", data=_form(), files=_cv_file()
    )
    iid = create.json()["interview_id"]

    detail = await app_client.get(f"/api/v1/interviews/{iid}")
    assert detail.status_code == 200
    assert detail.json()["id"] == iid

    listing = await app_client.get("/api/v1/interviews")
    assert listing.status_code == 200
    assert any(item["id"] == iid for item in listing.json())


async def test_get_missing_interview_404(app_client):
    resp = await app_client.get(
        "/api/v1/interviews/00000000-0000-0000-0000-000000000000"
    )
    assert resp.status_code == 404


async def test_join_token_marks_in_progress(app_client, monkeypatch):
    dispatched = []

    async def fake_dispatch(room_name, interview_id, language):
        dispatched.append(
            {
                "room_name": room_name,
                "interview_id": str(interview_id),
                "language": language,
            }
        )
        return {"dispatched": True}

    monkeypatch.setattr(
        livekit_service, "dispatch_interview_agent", fake_dispatch
    )

    create = await app_client.post(
        "/api/v1/interviews/generate-link", data=_form(), files=_cv_file()
    )
    iid = create.json()["interview_id"]

    token_resp = await app_client.get(f"/api/v1/interviews/{iid}/join-token")
    assert token_resp.status_code == 200
    tb = token_resp.json()
    assert tb["token"].count(".") == 2
    assert tb["room_name"] == f"interview-{iid}"
    assert tb["livekit_url"]
    assert dispatched == [
        {"room_name": f"interview-{iid}", "interview_id": iid, "language": "en"}
    ]

    detail = await app_client.get(f"/api/v1/interviews/{iid}")
    assert detail.json()["status"] == "in_progress"

    second_token = await app_client.get(f"/api/v1/interviews/{iid}/join-token")
    assert second_token.status_code == 200
    assert len(dispatched) == 1


async def test_transcript_append_persists_and_broadcasts_agent_turn(
    app_client, monkeypatch
):
    sent = []

    async def fake_send_room_data(room_name, payload):
        sent.append({"room_name": room_name, "payload": payload})

    monkeypatch.setattr(livekit_service, "send_room_data", fake_send_room_data)

    create = await app_client.post(
        "/api/v1/interviews/generate-link", data=_form(), files=_cv_file()
    )
    iid = create.json()["interview_id"]

    resp = await app_client.post(
        f"/api/v1/interviews/{iid}/transcript/append",
        json={"role": "agent", "content": "Welcome. Let's begin.", "ts": 1.5},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"ok": True, "turn_count": 1}
    assert sent == [
        {
            "room_name": f"interview-{iid}",
            "payload": {
                "type": "ui:agent_message",
                "message": "Welcome. Let's begin.",
            },
        }
    ]

    transcript = await app_client.get(f"/api/v1/interviews/{iid}/transcript")
    assert transcript.status_code == 200
    assert transcript.json()["conversation_history"] == [
        {"role": "agent", "content": "Welcome. Let's begin.", "ts": 1.5}
    ]


async def test_end_generates_report_then_fetch(app_client):
    create = await app_client.post(
        "/api/v1/interviews/generate-link", data=_form(), files=_cv_file()
    )
    iid = create.json()["interview_id"]

    end = await app_client.post(f"/api/v1/interviews/{iid}/end")
    assert end.status_code == 200
    report = end.json()["report"]
    assert report["is_mock"] is True
    assert end.json()["status"] == "completed"

    fetched = await app_client.get(f"/api/v1/interviews/{iid}/report")
    assert fetched.status_code == 200
    assert fetched.json()["report"]["interview_id"] == iid


async def test_report_before_end_is_404(app_client):
    create = await app_client.post(
        "/api/v1/interviews/generate-link", data=_form(), files=_cv_file()
    )
    iid = create.json()["interview_id"]

    resp = await app_client.get(f"/api/v1/interviews/{iid}/report")
    assert resp.status_code == 404


async def test_join_token_conflict_after_completed(app_client):
    create = await app_client.post(
        "/api/v1/interviews/generate-link", data=_form(), files=_cv_file()
    )
    iid = create.json()["interview_id"]
    await app_client.post(f"/api/v1/interviews/{iid}/end")

    resp = await app_client.get(f"/api/v1/interviews/{iid}/join-token")
    assert resp.status_code == 409
