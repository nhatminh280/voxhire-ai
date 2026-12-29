"""DELETE /api/cases/{cid}: a draft case nothing was sent for can be removed; any other case stays on record.
SQLite in memory, the route called directly (the `env` fixture of test_server_proctor). Run from the repo root:
    python -m pytest -q tests/test_delete_case.py        (needs backend/requirements.txt + pytest)
"""
import sys
from pathlib import Path

import pytest
from fastapi import HTTPException
from sqlalchemy import select

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from backend.app import services as sv  # noqa: E402
from backend.app.entities import (Activity, Candidate, Case, CaseDecision, Note, Participant, PhaseSession,  # noqa: E402
                                  now)
from backend.app.routes import hr  # noqa: E402
from tests.test_server_proctor import env  # noqa: E402,F401 - the fixture


def draft_case(env, name="Linh", candidate_id=None):
    """A case as the create form leaves it: three draft phases, an interviewer added to phase 3, no mail yet."""
    with env.db_session() as d:
        if candidate_id is None:
            cand = Candidate(full_name=name)
            d.add(cand)
            d.flush()
            candidate_id = cand.id
        c = Case(candidate_id=candidate_id, candidate_name=name, position="Backend")
        d.add(c)
        d.flush()
        for order, (type_, mode) in enumerate((("oa", "proctored"), ("screening", "ai_led"),
                                               ("interview", "human_led")), start=1):
            d.add(PhaseSession(case_id=c.id, order=order, type=type_, mode=mode, structure={}, live={}))
        d.flush()
        third = d.scalars(select(PhaseSession).where(PhaseSession.case_id == c.id, PhaseSession.order == 3)).one()
        dana = Participant(session_id=third.id, email="dana@example.com")
        d.add(dana)
        d.flush()
        d.add(Note(session_id=third.id, participant_id=dana.id, author="Dana", text="ask about Kafka"))
        return c.id, candidate_id


def delete(env, cid):
    with env.db_session() as d:
        return hr.delete_case(cid, db=d)


def test_a_draft_case_goes_with_its_phases_interviewers_and_candidate(env):
    cid, cand = draft_case(env)
    with env.db_session() as d:
        assert sv.case_dict(d, d.get(Case, cid))["deletable"] is True

    assert delete(env, cid) == {"deleted": cid}

    with env.db_session() as d:
        assert d.get(Case, cid) is None
        assert d.scalars(select(PhaseSession).where(PhaseSession.case_id == cid)).all() == []
        assert d.scalars(select(Participant)).all() == []
        assert d.scalars(select(Note)).all() == []
        assert d.get(Candidate, cand) is None
        [entry] = d.scalars(select(Activity).where(Activity.action == "case_deleted")).all()
        assert entry.case_id == cid and entry.detail["candidate"] == "Linh"
    assert ("phase_changed", {"case_id": cid}) in env.published


def test_the_candidate_stays_when_another_case_is_theirs(env):
    cid, cand = draft_case(env)
    other, _ = draft_case(env, candidate_id=cand)

    delete(env, cid)

    with env.db_session() as d:
        assert d.get(Candidate, cand) is not None
        assert d.get(Case, other) is not None


@pytest.mark.parametrize("change", [
    lambda c, s: setattr(s[0], "status", "invited"),
    lambda c, s: setattr(s[1], "candidate_mail_at", now()),  # skipped after its invite went out
    lambda c, s: (setattr(s[1], "status", "skipped"), setattr(s[1], "candidate_mail_at", now())),
    lambda c, s: setattr(s[0], "started_at", now()),
    lambda c, s: setattr(s[2].participants[0], "last_mail_at", now()),
    lambda c, s: setattr(c, "final_decision", "reject"),
    lambda c, s: setattr(c, "legal_hold", True),
])
def test_a_case_that_reached_someone_is_not_deleted(env, change):
    cid, _ = draft_case(env)
    with env.db_session() as d:
        c = d.get(Case, cid)
        change(c, c.sessions)

    with pytest.raises(HTTPException) as err:
        delete(env, cid)

    assert (err.value.status_code, err.value.detail) == (409, "case_not_draft")
    with env.db_session() as d:
        assert d.get(Case, cid) is not None
        assert sv.case_dict(d, d.get(Case, cid))["deletable"] is False


def test_a_phase_skipped_before_any_invite_still_allows_the_delete(env):
    cid, _ = draft_case(env)
    with env.db_session() as d:
        d.get(Case, cid).sessions[1].status = "skipped"

    assert delete(env, cid) == {"deleted": cid}


def test_an_unknown_case_is_404(env):
    with pytest.raises(HTTPException) as err:
        delete(env, "no-such-case")
    assert err.value.status_code == 404


def test_a_decision_row_of_the_case_goes_too(env):
    cid, _ = draft_case(env)
    with env.db_session() as d:
        d.add(CaseDecision(case_id=cid, decision="hold"))  # a stored draft decision, never completed nor mailed

    delete(env, cid)

    with env.db_session() as d:
        assert d.scalars(select(CaseDecision)).all() == []


def test_deleting_a_draft_case_removes_its_files(env):
    from backend.app import case_files
    cid, _ = draft_case(env)
    case_files.save(cid, "cv", "cv.pdf", b"%PDF-1.7")
    assert delete(env, cid) == {"deleted": cid}
    assert case_files.listing(cid) == {"jd": None, "cv": None}


def test_a_bucket_error_does_not_stop_the_delete(env, monkeypatch):
    from backend.app import case_files, media_store

    def down(*a, **k):
        raise media_store.StoreError("down")
    monkeypatch.setattr(case_files, "remove", down)
    cid, _ = draft_case(env)
    assert delete(env, cid) == {"deleted": cid}
