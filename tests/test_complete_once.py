"""Completing a case locks the case row first, so a double click or two HR tabs send one outcome mail. The race is
replayed on sqlite by committing the other tab's completion right before the route's own case lock (on Postgres that
commit lands while the route waits for the row)."""
import pytest
from fastapi import HTTPException

from backend.app import mail, services as sv
from backend.app.entities import Case, CaseDecision
from backend.app.routes import reports
from test_server_proctor import env  # noqa: F401 — the shared sqlite fixture


def _case(env):
    sid, _ = env.make(report=False)
    with env.db_session() as d:
        return d.get(sv.PhaseSession, sid).case_id


def _count_mail(monkeypatch):
    sent = []
    monkeypatch.setattr(mail, "send", lambda to, subject, body: sent.append(to) or "sent")
    return sent


def test_second_complete_racing_the_first_sends_no_mail(env, monkeypatch):
    cid = _case(env)
    sent = _count_mail(monkeypatch)
    real, calls = sv.lock_case, []

    def lock(db, c):
        calls.append(c)
        if len(calls) == 1:
            with env.db_session() as d:  # the other tab completed first
                d.get(Case, c).completed_at = sv.now()
        return real(db, c)
    monkeypatch.setattr(sv, "lock_case", lock)
    with env.db_session() as d, pytest.raises(HTTPException) as e:
        reports.complete(cid, reports.CompleteIn(decision="hire"), db=d)
    assert (e.value.status_code, e.value.detail) == (409, "already_completed")
    assert sent == []
    with env.db_session() as d:
        assert d.query(CaseDecision).filter_by(case_id=cid).count() == 0


def test_complete_sends_one_mail_and_a_repeat_is_refused(env, monkeypatch):
    cid = _case(env)
    sent = _count_mail(monkeypatch)
    with env.db_session() as d:
        reports.complete(cid, reports.CompleteIn(decision="hire"), db=d)
    with env.db_session() as d, pytest.raises(HTTPException) as e:
        reports.complete(cid, reports.CompleteIn(decision="hire"), db=d)
    assert e.value.detail == "already_completed"
    assert len(sent) == 1


def test_complete_of_a_missing_case_is_404(env):
    with env.db_session() as d, pytest.raises(HTTPException) as e:
        reports.complete("nope", reports.CompleteIn(decision="hire"), db=d)
    assert (e.value.status_code, e.value.detail) == (404, "case_not_found")


def test_mail_is_sent_after_the_completion_commit(env, monkeypatch):
    cid = _case(env)
    seen = []

    def send(to, subject, body):
        with env.db_session() as other:  # a fresh session sees the committed completion and its "sending" row
            seen.append((other.get(Case, cid).completed_at is not None,
                         [x.mail_status for x in other.query(CaseDecision).filter_by(case_id=cid)]))
        return "sent"
    monkeypatch.setattr(mail, "send", send)
    with env.db_session() as d:
        out = reports.complete(cid, reports.CompleteIn(decision="hire"), db=d)
    assert seen == [(True, ["sending"])]
    assert out["mail_status"] == "sent"
    with env.db_session() as d:
        row = d.query(CaseDecision).filter_by(case_id=cid).one()
        assert (row.mail_status, row.mail_sent_at is not None) == ("sent", True)
