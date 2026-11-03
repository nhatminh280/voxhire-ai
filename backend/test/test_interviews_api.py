import asyncio
import io
import json
from datetime import datetime, timedelta, timezone

import pytest
from app.services import inspector_agent, livekit_service
from app.services.inspector_agent import _to_backward_compatible

CV_BYTES = (
    b"Nguyen Van A\n"
    b"a.nguyen@example.com\n"
    b"+84 912 345 678\n\n"
    b"Skills\nPython, FastAPI, PostgreSQL\n\n"
    b"Experience\nBackend Engineer at FooCorp\n"
)

MOCK_REPORT = {
    "candidate_name": "Test Candidate",
    "position": "Backend Engineer",
    "track": "tech",
    "overall_score": 4.0,
    "recommendation": "hire",
    "summary": "Solid answers with concrete examples.",
    "competencies": [
        {
            "name": "Technical depth",
            "score": 4.2,
            "weight": 0.6,
            "rationale": "Explained trade-offs concretely.",
        },
        {
            "name": "Communication",
            "score": 3.8,
            "weight": 0.4,
            "rationale": "Clear, structured answers.",
        },
    ],
    "strengths": ["Concrete examples from real work."],
    "concerns": [],
    "red_flags": [],
    "coding_eval": None,
    "integrity": {
        "total_violations": 0,
        "high_severity_count": 0,
        "counts_by_kind": {},
        "risk": "clean",
        "note": "No anomalies detected during the session.",
    },
    "is_mock": True,
}


def _cv_file():
    return {"cv_file": ("cv.txt", io.BytesIO(CV_BYTES), "text/plain")}


def _form():
    return {
        "jd_text": "We need a Python/FastAPI backend engineer.",
        "position": "Backend Engineer",
        "special_requirements": "Focus on system design.",
    }


async def _create(client):
    resp = await client.post(
        "/api/v1/interviews/generate-link", data=_form(), files=_cv_file()
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["interview_id"]


async def _wait_status(client, interview_id, status, tries: int = 50):
    """Poll the detail endpoint until the background task lands (or fail)."""
    for _ in range(tries):
        detail = await client.get(f"/api/v1/interviews/{interview_id}")
        if detail.json().get("status") == status:
            return detail.json()
        await asyncio.sleep(0.1)
    pytest.fail(f"interview never reached status {status!r}")


async def _wait_plan(client, interview_id, tries: int = 50):
    """Poll the detail endpoint until background planning lands the plan."""
    for _ in range(tries):
        detail = await client.get(f"/api/v1/interviews/{interview_id}")
        body = detail.json()
        if body.get("plan"):
            return body
        await asyncio.sleep(0.1)
    pytest.fail("background planning never landed the plan")


async def _draft(client, **form_extra):
    """Create a draft and wait for the background plan (review-ready)."""
    resp = await client.post(
        "/api/v1/interviews/draft",
        data={**_form(), **form_extra},
        files=_cv_file(),
    )
    assert resp.status_code == 201, resp.text
    body = resp.json()
    await _wait_plan(client, body["interview_id"])
    return body["interview_id"]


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


async def test_draft_full_flow(app_client):
    """Review-before-link: the 201 returns with a DRAFT row (no link, no
    email), then the background task lands plan + assignment while the row
    stays DRAFT — the link is only minted at approval."""
    resp = await app_client.post(
        "/api/v1/interviews/draft", data=_form(), files=_cv_file()
    )
    assert resp.status_code == 201, resp.text
    body = resp.json()

    assert body["status"] == "draft"
    assert "meeting_url" not in body  # DraftResponse never carries a link
    assert body["scheduled_at"]
    assert body["cv_fields"]["email"] == "a.nguyen@example.com"

    detail = await _wait_plan(app_client, body["interview_id"])
    assert detail["status"] == "draft"  # planning does NOT advance the status
    assert detail["plan"]["interview_brief"]
    assert detail["assignment"]["type"] == "coding"
    assert detail["coding_assistant_enabled"] is False
    assert detail["meeting_url"] is None
    assert detail["room_name"] is None


async def test_draft_sends_no_invite_email(app_client, monkeypatch):
    """No invite at draft time — the email moves to approval."""
    from app.services import mail_service

    invites = []

    async def fake_invite(interview):
        invites.append(interview.id)
        return None

    monkeypatch.setattr(mail_service, "send_interview_invite", fake_invite)

    resp = await app_client.post(
        "/api/v1/interviews/draft", data=_form(), files=_cv_file()
    )
    assert resp.status_code == 201, resp.text
    await _wait_plan(app_client, resp.json()["interview_id"])
    assert invites == []  # not at draft, not when planning lands


async def test_draft_rejects_empty_cv(app_client):
    files = {"cv_file": ("empty.txt", io.BytesIO(b""), "text/plain")}
    resp = await app_client.post(
        "/api/v1/interviews/draft", data=_form(), files=files
    )
    assert resp.status_code == 400


async def test_draft_rejects_bad_scheduled_at(app_client):
    resp = await app_client.post(
        "/api/v1/interviews/draft",
        data={**_form(), "scheduled_at": "not-a-date"},
        files=_cv_file(),
    )
    assert resp.status_code == 422


# ── P8(b): refine + approve + guards + resend ───────────────────────────────


async def test_approve_schedules_and_sends_the_invite_exactly_once(
    app_client, monkeypatch
):
    """The review gate: approve mints the room + meeting link, flips the row
    to SCHEDULED and sends the ONE invite email (the only place it is sent —
    draft time sends nothing)."""
    from app.services import mail_service
    from app.services.mail_service import InviteMailResult

    invites = []

    async def fake_invite(interview):
        invites.append(str(interview.id))
        return InviteMailResult(sent=True)

    monkeypatch.setattr(mail_service, "send_interview_invite", fake_invite)

    iid = await _draft(app_client)
    assert invites == []  # nothing before approval

    resp = await app_client.post(f"/api/v1/interviews/{iid}/approve")
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["status"] == "scheduled"
    assert body["meeting_url"].endswith(f"/interview/{iid}")
    assert body["room_name"] == f"interview-{iid}"
    assert body["scheduled_at"]
    assert body["invite_email_sent"] is True
    assert body["plan"]["interview_brief"]  # the reviewed plan rides along

    assert invites == [iid]  # sent once, at approval

    detail = await app_client.get(f"/api/v1/interviews/{iid}")
    assert detail.json()["status"] == "scheduled"
    assert detail.json()["meeting_url"].endswith(f"/interview/{iid}")


async def test_approve_rejects_non_draft(app_client):
    iid = await _create(app_client)  # the alias lands SCHEDULED directly
    resp = await app_client.post(f"/api/v1/interviews/{iid}/approve")
    assert resp.status_code == 409


async def test_approve_rejects_explicit_full_slot(app_client, monkeypatch):
    """DRAFT rows hold no slot capacity, so an explicit slot is re-checked at
    approve time: taken meanwhile → 409, the draft stays DRAFT."""
    from app.config import settings

    monkeypatch.setattr(settings, "max_concurrent_sessions", 1)
    slot = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()

    resp = await app_client.post(
        "/api/v1/interviews/draft",
        data={**_form(), "scheduled_at": slot},
        files=_cv_file(),
    )
    assert resp.status_code == 201, resp.text
    iid = resp.json()["interview_id"]

    # The alias fills that slot (draft rows do not count toward capacity).
    fill = await app_client.post(
        "/api/v1/interviews/generate-link",
        data={**_form(), "scheduled_at": slot},
        files=_cv_file(),
    )
    assert fill.status_code == 201, fill.text

    await _wait_plan(app_client, iid)
    approve = await app_client.post(
        f"/api/v1/interviews/{iid}/approve", json={"scheduled_at": slot}
    )
    assert approve.status_code == 409
    detail = await app_client.get(f"/api/v1/interviews/{iid}")
    assert detail.json()["status"] == "draft"  # unchanged by the rejection


async def test_approve_auto_repicks_a_taken_held_slot(app_client, monkeypatch):
    """Without an explicit slot, the held slot is re-validated: taken
    meanwhile → the next available slot is auto-picked, not a 409."""
    from app.config import settings

    monkeypatch.setattr(settings, "max_concurrent_sessions", 1)
    slot = datetime.now(timezone.utc) + timedelta(hours=2)

    resp = await app_client.post(
        "/api/v1/interviews/draft",
        data={**_form(), "scheduled_at": slot.isoformat()},
        files=_cv_file(),
    )
    assert resp.status_code == 201, resp.text
    iid = resp.json()["interview_id"]

    fill = await app_client.post(
        "/api/v1/interviews/generate-link",
        data={**_form(), "scheduled_at": slot.isoformat()},
        files=_cv_file(),
    )
    assert fill.status_code == 201, fill.text

    await _wait_plan(app_client, iid)
    approve = await app_client.post(f"/api/v1/interviews/{iid}/approve")
    assert approve.status_code == 201, approve.text
    assert approve.json()["status"] == "scheduled"
    # re-picked: not the taken held slot, still a valid future slot
    assert approve.json()["scheduled_at"] != slot.isoformat()
    detail = await app_client.get(f"/api/v1/interviews/{iid}")
    assert detail.json()["scheduled_at"] != slot.isoformat()
    assert detail.json()["meeting_url"].endswith(f"/interview/{iid}")


async def test_draft_join_token_is_forbidden(app_client):
    """No room or link exists for a draft — the candidate cannot join."""
    iid = await _draft(app_client)
    resp = await app_client.get(f"/api/v1/interviews/{iid}/join-token")
    assert resp.status_code == 403
    assert resp.json()["detail"]["code"] == "draft_not_approved"


async def test_draft_live_session_endpoints_are_rejected(app_client):
    """/end, transcript append, switch-mode and send-agent-message all reject
    a DRAFT — there is no live session before approval."""
    iid = await _draft(app_client)

    end = await app_client.post(f"/api/v1/interviews/{iid}/end")
    assert end.status_code == 409

    append = await app_client.post(
        f"/api/v1/interviews/{iid}/transcript/append",
        json={"role": "agent", "content": "hello", "ts": 1.0},
    )
    assert append.status_code == 409

    switch = await app_client.post(
        f"/api/v1/interviews/{iid}/switch-mode?mode=interview"
    )
    assert switch.status_code == 409

    send = await app_client.post(
        f"/api/v1/interviews/{iid}/send-agent-message",
        json={"message": "hello"},
    )
    assert send.status_code == 409


async def test_refine_persists_the_updated_question_set(
    app_client, monkeypatch
):
    from unittest.mock import AsyncMock

    from app.schemas.plan import InterviewPlan, PlanPhase, PlanQuestion
    from app.services import planning_agent

    iid = await _draft(app_client)
    detail = await app_client.get(f"/api/v1/interviews/{iid}")
    current = InterviewPlan.model_validate(detail.json()["plan"])
    assert current.phases is None  # the stub plan is v1-shaped

    refined = current.model_copy(
        update={
            "phases": [
                PlanPhase(
                    id="phase-1",
                    kind="qa",
                    title="Core Q&A",
                    questions=[
                        PlanQuestion(
                            id="qa-1",
                            text="Deep-dive: design a rate limiter.",
                        )
                    ],
                )
            ]
        }
    )
    monkeypatch.setattr(
        planning_agent, "refine_plan", AsyncMock(return_value=refined)
    )

    resp = await app_client.post(
        f"/api/v1/interviews/{iid}/plan/refine",
        json={"message": "Probe system design harder."},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["restarted"] is False
    assert body["error"] is None
    assert body["plan"]["phases"][0]["questions"][0]["text"] == (
        "Deep-dive: design a rate limiter."
    )
    # briefs carried over untouched
    assert body["plan"]["interview_brief"] == current.interview_brief

    # the refined set is PERSISTED, not just echoed
    after = await app_client.get(f"/api/v1/interviews/{iid}")
    assert after.json()["status"] == "draft"  # refine does not approve
    assert after.json()["plan"]["phases"][0]["questions"][0]["text"] == (
        "Deep-dive: design a rate limiter."
    )


async def test_refine_failure_keeps_the_previous_plan(app_client, monkeypatch):
    """A failed refine NEVER persists garbage: HTTP 200 with the previous
    plan + a visible error, the stored row unchanged."""
    from unittest.mock import AsyncMock

    from app.services import planning_agent

    iid = await _draft(app_client)
    before = await app_client.get(f"/api/v1/interviews/{iid}")
    previous_plan = before.json()["plan"]

    monkeypatch.setattr(
        planning_agent,
        "refine_plan",
        AsyncMock(side_effect=RuntimeError("planning service down")),
    )

    resp = await app_client.post(
        f"/api/v1/interviews/{iid}/plan/refine",
        json={"message": "Make it harder."},
    )
    assert resp.status_code == 200, resp.text  # not a 500 — reviewable state
    body = resp.json()
    assert body["error"].startswith("refine_failed")
    assert body["plan"] == previous_plan  # the previous plan rides along

    after = await app_client.get(f"/api/v1/interviews/{iid}")
    assert after.json()["plan"] == previous_plan  # stored row unchanged


async def test_refine_rejects_non_draft(app_client):
    iid = await _create(app_client)
    resp = await app_client.post(
        f"/api/v1/interviews/{iid}/plan/refine",
        json={"message": "Change the questions."},
    )
    assert resp.status_code == 409


async def test_refine_rejects_empty_message(app_client):
    iid = await _draft(app_client)
    resp = await app_client.post(
        f"/api/v1/interviews/{iid}/plan/refine",
        json={"message": ""},
    )
    assert resp.status_code == 422


async def test_refine_restarts_planning_on_a_planless_draft(
    app_client, monkeypatch
):
    """Recovery for a lost background task: a draft with no plan (planning
    failed) gets its planning kicked again instead of refining nothing."""
    from unittest.mock import AsyncMock

    from app.services import assignment_agent, planning_agent

    monkeypatch.setattr(
        planning_agent,
        "generate_plan",
        AsyncMock(side_effect=RuntimeError("planning down")),
    )
    monkeypatch.setattr(
        assignment_agent,
        "generate_assignment",
        AsyncMock(side_effect=RuntimeError("assignment down")),
    )

    resp = await app_client.post(
        "/api/v1/interviews/draft", data=_form(), files=_cv_file()
    )
    assert resp.status_code == 201, resp.text
    iid = resp.json()["interview_id"]
    await asyncio.sleep(0.5)  # let the background task fail
    detail = await app_client.get(f"/api/v1/interviews/{iid}")
    assert detail.json()["plan"] is None  # stayed DRAFT with no plan

    refine = await app_client.post(
        f"/api/v1/interviews/{iid}/plan/refine",
        json={"message": "Retry the plan."},
    )
    assert refine.status_code == 200, refine.text
    body = refine.json()
    assert body["restarted"] is True
    assert body["plan"] is None
    assert body["error"] is None

    # DETERMINISM (suite-breaking without this): the refine route kicked a
    # SECOND fire-and-forget planning task; if this test ends while it is
    # mid-flight, the per-test event loop (asyncio_default_fixture_loop_scope
    # = function) abandons the task with its DB transaction OPEN — the next
    # test's drop_all then blocks forever on that connection's ACCESS SHARE
    # lock. Wait for the task (it fails fast: both agents are patched to
    # raise) before letting the test finish.
    from app.api.interviews._shared import _plan_tasks

    for _ in range(50):  # ~5s ceiling
        if not _plan_tasks:
            break
        await asyncio.sleep(0.1)
    assert not _plan_tasks, "restarted planning task never settled"


async def test_resend_invite_rejects_non_scheduled(app_client):
    """A draft has no link to resend; only SCHEDULED interviews do."""
    iid = await _draft(app_client)
    resp = await app_client.post(f"/api/v1/interviews/{iid}/resend-invite")
    assert resp.status_code == 409


async def test_resend_invite_remints_the_meeting_url(app_client, monkeypatch):
    """Stale-tunnel fix: the resend re-mints the link from the CURRENT public
    URL config before sending, and persists it."""
    from app.services import livekit_service, mail_service
    from app.services.mail_service import InviteMailResult

    iid = await _create(app_client)
    detail = await app_client.get(f"/api/v1/interviews/{iid}")
    old_url = detail.json()["meeting_url"]

    fresh_url = f"https://fresh-tunnel.example.com/interview/{iid}"
    monkeypatch.setattr(
        livekit_service, "meeting_url_for", lambda _id: fresh_url
    )

    sent_urls = []

    async def fake_invite(interview):
        sent_urls.append(interview.meeting_url)
        return InviteMailResult(sent=True)

    monkeypatch.setattr(mail_service, "send_interview_invite", fake_invite)

    resp = await app_client.post(f"/api/v1/interviews/{iid}/resend-invite")
    assert resp.status_code == 200, resp.text
    assert resp.json()["sent"] is True

    assert sent_urls == [fresh_url]  # the email carries the re-minted link
    after = await app_client.get(f"/api/v1/interviews/{iid}")
    assert after.json()["meeting_url"] == fresh_url != old_url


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

    # Simulate the room state: after the first dispatch the agent IS in the
    # room, so a second join-token call must not dispatch it again. (The
    # route checks the real LiveKit server; unpatched it would depend on a
    # live server reporting an empty room.)
    room_checks = []

    async def fake_agent_in_room(room_name):
        room_checks.append(room_name)
        return len(room_checks) > 1

    monkeypatch.setattr(livekit_service, "agent_in_room", fake_agent_in_room)

    # A slot that is already open for joining: the join gate opens at
    # scheduled_at − slot_open_buffer_minutes (10), so a slot 5 minutes out
    # is joinable now. Without this the auto-picked future slot 403s with
    # session_not_open.
    slot = datetime.now(timezone.utc) + timedelta(minutes=5)
    create = await app_client.post(
        "/api/v1/interviews/generate-link",
        data={**_form(), "scheduled_at": slot.isoformat()},
        files=_cv_file(),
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


async def test_transcript_append_persists_engine_tags(app_client):
    """P10b: the question-engine tags (phase_id / question_id / kind) persist
    additively and round-trip through the GET transcript endpoint."""
    create = await app_client.post(
        "/api/v1/interviews/generate-link", data=_form(), files=_cv_file()
    )
    iid = create.json()["interview_id"]

    turns = [
        {
            "role": "agent",
            "content": "In one sentence: what is data leakage?",
            "ts": 1.5,
            "phase_id": "phase-2",
            "question_id": "quiz-1",
            "kind": "ask",
        },
        {
            "role": "candidate",
            "content": "Target data sneaking into features.",
            "ts": 2.5,
            "phase_id": "phase-2",
            "question_id": "quiz-1",
            "kind": "answer",
        },
        # An untagged turn in between stays byte-identical to the legacy
        # format (no empty tag keys).
        {"role": "agent", "content": "Good.", "ts": 3.0},
    ]
    for turn in turns:
        resp = await app_client.post(
            f"/api/v1/interviews/{iid}/transcript/append", json=turn
        )
        assert resp.status_code == 200, resp.text

    transcript = await app_client.get(f"/api/v1/interviews/{iid}/transcript")
    assert transcript.status_code == 200
    assert transcript.json()["conversation_history"] == turns


async def test_transcript_append_rejects_unknown_kind(app_client):
    create = await app_client.post(
        "/api/v1/interviews/generate-link", data=_form(), files=_cv_file()
    )
    iid = create.json()["interview_id"]

    resp = await app_client.post(
        f"/api/v1/interviews/{iid}/transcript/append",
        json={
            "role": "agent",
            "content": "q",
            "kind": "nonsense",
        },
    )
    assert resp.status_code == 422


async def test_end_evaluates_then_report_tolerates_missing_pdf(
    app_client, monkeypatch
):
    """The P4 mock-report read path: /end → background scoring → COMPLETED
    with a report that carries NO PDF — /report still serves it, /report.pdf
    404s instead of crashing, and the is_mock marker survives storage."""
    iid = await _create(app_client)

    async def fake_generate_report(interview, proctor_events=None):
        # The real service applies the compat transform before returning;
        # mirror that so the stored report has the frontend keys.
        return _to_backward_compatible(dict(MOCK_REPORT)), None

    monkeypatch.setattr(
        inspector_agent, "generate_report", fake_generate_report
    )

    end = await app_client.post(f"/api/v1/interviews/{iid}/end")
    assert end.status_code == 200, end.text
    # /end returns immediately — scoring runs in the background
    assert end.json()["status"] == "evaluating"
    assert end.json()["report"] is None

    detail = await _wait_status(app_client, iid, "completed")
    assert detail["report"]["is_mock"] is True  # marker preserved, not forced off
    # backward-compat keys the frontend ReportBlock reads are present
    assert detail["report"]["competency_scores"][0]["competency"] == "Technical depth"
    assert detail["report"]["interview_summary"] == "Solid answers with concrete examples."

    fetched = await app_client.get(f"/api/v1/interviews/{iid}/report")
    assert fetched.status_code == 200
    body = fetched.json()
    assert body["report"]["is_mock"] is True
    assert body["report_path"] is None

    # the PDF-less read path: no stored object → 404, not 500
    pdf = await app_client.get(f"/api/v1/interviews/{iid}/report.pdf")
    assert pdf.status_code == 404


async def test_report_before_end_is_404(app_client):
    iid = await _create(app_client)

    resp = await app_client.get(f"/api/v1/interviews/{iid}/report")
    assert resp.status_code == 404


async def test_join_token_conflict_after_completed(app_client, monkeypatch):
    async def fake_generate_report(interview, proctor_events=None):
        return _to_backward_compatible(dict(MOCK_REPORT)), None

    monkeypatch.setattr(
        inspector_agent, "generate_report", fake_generate_report
    )

    iid = await _create(app_client)
    await app_client.post(f"/api/v1/interviews/{iid}/end")
    await _wait_status(app_client, iid, "completed")

    resp = await app_client.get(f"/api/v1/interviews/{iid}/join-token")
    assert resp.status_code == 409


async def test_events_stream_relays_plan_ready_then_closes_on_report_ready(
    app_client,
):
    """The /events SSE channel carries a draft's plan_ready without ending
    the stream and still closes on report_ready (the only break condition).

    Deterministic seam test: a feeder task fires the events straight into
    the module registry (the same function _plan_background calls), waiting
    first for the route to register its subscriber queue — so nothing
    depends on background-task timing. The response completes exactly when
    the server-side loop breaks on report_ready. (httpx's ASGITransport
    buffers the body, so reactive client.stream consumption would deadlock
    against the infinite keepalive loop — hence the feeder.)
    """
    from app.api.interviews._shared import _notify_event, _sse_queues

    iid = await _create(app_client)
    key = str(iid)

    async def _feeder() -> None:
        # Wait until the route has registered its subscriber queue.
        for _ in range(250):  # ~5s ceiling
            if _sse_queues.get(key):
                break
            await asyncio.sleep(0.02)
        await _notify_event(key, "plan_ready")
        await _notify_event(key, "report_ready")

    feeder = asyncio.create_task(_feeder())
    resp = await app_client.get(f"/api/v1/interviews/{iid}/events")
    await feeder

    assert resp.status_code == 200
    events = [
        json.loads(line[len("data: "):])["event"]
        for line in resp.text.splitlines()
        if line.startswith("data: ")
    ]
    assert events == ["connected", "plan_ready", "report_ready"]
