"""People slice on PostgreSQL (SOW-13 §5.1): what SQLite cannot prove.

The phase renumbering against the real unique (interview_id, order)
constraint, the lookup on the real columns, and the interviewer join with a
real HR token. Skipped without TEST_DATABASE_URL (see conftest.app_client).
"""

import asyncio
import io

import pytest
from jose import jwt

_REVIEWED = {"reviewed": ["questions", "assignment", "script"]}


async def _draft(client, **form) -> str:
    resp = await client.post(
        "/api/v1/interviews/draft",
        data={"jd_text": "Python backend engineer.", "position": "Backend Engineer", **form},
        files={"cv_file": ("cv.txt", io.BytesIO(b"Nguyen Van A\nPython\n"), "text/plain")},
    )
    assert resp.status_code == 201, resp.text
    iid = resp.json()["interview_id"]
    for _ in range(50):  # the background plan (approve needs it)
        if (await client.get(f"/api/v1/interviews/{iid}")).json().get("plan"):
            return iid
        await asyncio.sleep(0.1)
    pytest.fail("background planning never landed the plan")


async def test_phases_renumber_around_the_unique_order(app_client):
    iid = await _draft(app_client)
    add = {"type": "technical", "mode": "human_led"}
    technical = (await app_client.post(f"/api/v1/interviews/{iid}/sessions", json=add)).json()
    extra = (await app_client.post(f"/api/v1/interviews/{iid}/sessions", json=add)).json()
    screening = (await app_client.post(f"/api/v1/interviews/{iid}/sessions",
                                       json={"type": "screening", "mode": "ai_led"})).json()

    resp = await app_client.post(f"/api/v1/interviews/{iid}/phases")

    assert resp.status_code == 200, resp.text
    assert [(p["id"], p["order"], p["type"]) for p in resp.json()] == [
        (iid, 1, "oa"), (screening["id"], 2, "screening"), (technical["id"], 3, "technical")]
    listed = (await app_client.get(f"/api/v1/interviews/{iid}/sessions")).json()
    assert [(s["id"], s["order"]) for s in listed] == [
        (iid, 1), (screening["id"], 2), (technical["id"], 3), (extra["id"], 4)]
    again = await app_client.post(f"/api/v1/interviews/{iid}/phases")
    assert [p["id"] for p in again.json()] == [iid, screening["id"], technical["id"]]


async def test_a_new_case_gets_two_new_sessions(app_client):
    iid = await _draft(app_client)
    phases = (await app_client.post(f"/api/v1/interviews/{iid}/phases")).json()
    assert [(p["order"], p["type"], p["mode"]) for p in phases] == [
        (1, "oa", "proctored"), (2, "screening", "ai_led"), (3, "technical", "human_led")]
    overview = (await app_client.get(f"/api/v1/interviews/{iid}/overview")).json()
    assert [p["session"]["id"] for p in overview["phases"]] == [p["id"] for p in phases]


async def test_lookup_matches_the_normalised_contact(app_client):
    first = await _draft(app_client, candidate_email=" Ana@Example.com ",
                         candidate_phone="+84 912 345 678")
    found = (await app_client.get("/api/v1/candidates/lookup",
                                  params={"email": "ANA@example.com", "phone": ""})).json()
    assert [m["interview_id"] for m in found["matches"]] == [first]
    by_phone = (await app_client.get("/api/v1/candidates/lookup",
                                     params={"phone": "0912345678"})).json()
    [match] = by_phone["matches"]
    assert (match["candidate_email"], match["candidate_phone"], match["mine"]) == (
        "ana@example.com", "0912345678", True)


async def test_an_interviewer_joins_with_a_real_hr_token(app_client):
    iid = await _draft(app_client)
    _, _, technical = (await app_client.post(f"/api/v1/interviews/{iid}/phases")).json()
    sid = technical["id"]
    resp = await app_client.post(f"/api/v1/sessions/{sid}/approve", json=_REVIEWED)
    assert resp.status_code == 201, resp.text

    joined = await app_client.post(
        f"/api/v1/sessions/{sid}/interviewer-join", json={"name": "Dana"},
        headers={"Authorization": f"Bearer {app_client.hr_token}"},
    )

    assert joined.status_code == 200, joined.text
    body = joined.json()
    assert body["identity"].startswith("iv-") and body["room"] == f"interview-{sid}"
    assert jwt.get_unverified_claims(body["token"])["video"]["canPublishData"] is True
    rows = (await app_client.get(f"/api/v1/sessions/{sid}/interviewers")).json()
    assert [(r["display_name"], r["email"]) for r in rows] == [("Dana", None)]
