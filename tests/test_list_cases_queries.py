"""GET /api/cases: a fixed number of queries however many cases there are, and the same payload as the
per-case case_dict. Run from the repo root: python -m pytest -q tests/test_list_cases_queries.py"""
import json
import sys
from pathlib import Path

from sqlalchemy import event, select

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from backend.app import services as sv  # noqa: E402
from backend.app.entities import (Case, CaseDecision, IntegrityEvent, RescheduleRequest, now)  # noqa: E402
from backend.app.routes import hr  # noqa: E402
from tests.test_delete_case import draft_case  # noqa: E402
from tests.test_server_proctor import env  # noqa: E402,F401 - the fixture


def populate(env, cid):
    """Give a case a reschedule request, integrity events of mixed review state and a decision."""
    with env.db_session() as d:
        c = d.get(Case, cid)
        oa, scr, iv = c.sessions
        oa.status = "in_progress"
        d.add(RescheduleRequest(session_id=scr.id, reason="sick", proposed=[], status="open"))
        for i, st in enumerate(("unreviewed", "confirmed", "dismissed")):
            d.add(IntegrityEvent(session_id=oa.id, kind="tab_switch", severity="high", counted=True,
                                 review_status=st, details={}, episode_id=f"e{i}", started_at=now()))
        d.add(CaseDecision(case_id=cid, decision="hold", mail_status="failed: x"))


def make_cases(env, n):
    for i in range(n):
        cid, _ = draft_case(env, name=f"Cand {i}")
        populate(env, cid)


def count_queries(env, fn):
    seen = []

    def hook(conn, cursor, statement, params, context, many):
        seen.append(statement)
    event.listen(env.engine, "before_cursor_execute", hook)
    try:
        fn()
    finally:
        event.remove(env.engine, "before_cursor_execute", hook)
    return len(seen)


def list_cases(env):
    with env.db_session() as d:
        return hr.list_cases(q="", db=d)


def test_list_cases_query_count_is_constant(env):
    make_cases(env, 2)
    two = count_queries(env, lambda: list_cases(env))
    make_cases(env, 8)
    ten = count_queries(env, lambda: list_cases(env))
    assert two == ten


def test_list_cases_payload_unchanged(env):
    make_cases(env, 2)
    with env.db_session() as d:
        old = []
        for c in d.scalars(select(Case).order_by(Case.created_at.desc())):
            x = sv.case_dict(d, c, full=False)  # the per-case path the list used before
            nxt = [s["scheduled_at"] for s in x["sessions"] if s["state"] == "invited" and s["scheduled_at"]]
            x["next_event"] = min(nxt) if nxt else None
            old.append(x)
    new = list_cases(env)
    assert any(s["reschedule_request"] for c in new for s in c["sessions"])
    assert any(c["integrity"]["unreviewed"] or c["integrity"]["confirmed"] for c in new)
    assert new[0]["outcome_mail_status"] == "failed: x"
    assert json.dumps(new, sort_keys=True, default=str) == json.dumps(old, sort_keys=True, default=str)
