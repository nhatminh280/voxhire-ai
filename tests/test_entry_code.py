"""LINK_OTP: a mailed link opens nothing until the code sent to its mailbox is typed; one device at a time.
Run from the repo root: python -m pytest -q tests/test_entry_code.py"""
import re

import pytest

from backend.app import config, entry_code, mail, security, services as sv
from backend.app.entities import Activity, Candidate, Case, Participant, PhaseSession, RescheduleRequest, User
from test_recording_limits import client  # noqa: F401
from test_server_proctor import env  # noqa: F401


@pytest.fixture
def box(monkeypatch):
    sent = []
    monkeypatch.setattr(config, "LINK_OTP", True)
    monkeypatch.setattr(mail, "send", lambda to, subject, body, *a, **k: (sent.append((to, subject, body)), "sent")[1])
    monkeypatch.setattr(entry_code.events, "publish", lambda *a, **k: None)
    return sent


@pytest.fixture
def clock(monkeypatch):
    t = [1_000_000.0]
    monkeypatch.setattr(entry_code.time, "time", lambda: t[0])
    return t


def make(env, status="invited", type_="oa", email="lan.nguyen@x.io"):  # noqa: F811
    with env.db_session() as d:
        cand = Candidate(full_name="Lan")
        d.add(cand)
        d.flush()
        case = Case(candidate_id=cand.id, candidate_name="Lan", candidate_email=email, position="Dev", language="vi")
        d.add(case)
        d.flush()
        s = PhaseSession(case_id=case.id, order=1, type=type_, mode="proctored" if type_ == "oa" else "human_led",
                         status=status, structure={}, live={"kept": 1}, scheduled_at=sv.now(), duration_min=60,
                         consent_at=sv.now())
        d.add(s)
        d.flush()
        return s.id, security.candidate_token(s.id, case.id, s.link_version)


def h(token):
    return {"Authorization": f"Bearer {token}"}


def last_code(box):
    return re.search(r"\b\d{6}\b", box[-1][2]).group()


def let_in(client, box, sid, link):  # noqa: F811
    assert client.post(f"/api/c/{sid}/verify/send", headers=h(link)).status_code == 200
    r = client.post(f"/api/c/{sid}/verify/check", json={"code": last_code(box)}, headers=h(link))
    assert r.status_code == 200, r.text
    return r.json()["token"]


def detail(r):
    return r.status_code, r.json()["detail"]


def test_flag_off_works_as_before(env, client):  # noqa: F811
    sid, link = make(env)
    assert client.get(f"/api/c/{sid}", headers=h(link)).json()["candidate_name"] == "Lan"
    assert detail(client.post(f"/api/c/{sid}/verify/send", headers=h(link))) == (409, "verify_off")


def test_link_alone_shows_no_name_and_opens_nothing(env, client, box):  # noqa: F811
    sid, link = make(env, status="in_progress")
    r = client.get(f"/api/c/{sid}", headers=h(link))
    assert r.json()["verify_required"] is True and r.json()["email"] == "l***@x.io"
    assert "Lan" not in r.text and "Dev" not in r.text and "lan.nguyen" not in r.text
    for method, path in (("post", f"/api/c/{sid}/consent"), ("get", f"/api/c/{sid}/oa"), ("post", f"/api/c/{sid}/oa/start"),
                         ("post", f"/api/room/{sid}/livekit"), ("post", f"/api/room/{sid}/recordings"),
                         ("get", f"/api/room/{sid}/scratch")):
        kw = {"json": {"accepted": True}} if path.endswith("consent") else {}
        assert detail(getattr(client, method)(path, headers=h(link), **kw)) == (403, "verify_required"), path


def test_code_lets_this_device_in(env, client, box):  # noqa: F811
    sid, link = make(env)
    token = let_in(client, box, sid, link)
    assert box[-1][0] == "lan.nguyen@x.io"
    assert client.get(f"/api/c/{sid}", headers=h(token)).json()["candidate_name"] == "Lan"
    assert client.get(f"/api/c/{sid}/oa", headers=h(token)).status_code == 200
    assert security.decode(token)["exp"] == pytest.approx(security.decode(link)["exp"], abs=61)
    live = env.session(sid).live
    assert live["kept"] == 1 and last_code(box) not in str(live)  # only a digest is stored
    # a code works once
    assert detail(client.post(f"/api/c/{sid}/verify/check", json={"code": last_code(box)}, headers=h(link))) == (410, "code_expired")


def test_new_device_takes_over_during_the_test(env, client, box, clock):  # noqa: F811
    sid, link = make(env, status="in_progress")
    old = let_in(client, box, sid, link)
    clock[0] += 61
    new = let_in(client, box, sid, link)
    assert client.get(f"/api/c/{sid}/oa", headers=h(new)).status_code == 200
    for path in (f"/api/c/{sid}", f"/api/c/{sid}/oa", f"/api/room/{sid}/scratch"):
        assert detail(client.get(path, headers=h(old))) == (409, "device_replaced")
    with env.db_session() as d:
        rows = [a for a in d.query(Activity) if a.action == "device_verified"]
        assert len(rows) == 2
        assert entry_code.entry_dict(d.get(PhaseSession, sid), "candidate", "lan.nguyen@x.io") == {"verified": True, "devices": 2}


def test_five_wrong_codes_cancel_the_code(env, client, box):  # noqa: F811
    sid, link = make(env)
    client.post(f"/api/c/{sid}/verify/send", headers=h(link))
    good = last_code(box)
    bad = "000000" if good != "000000" else "111111"
    for _ in range(5):
        assert detail(client.post(f"/api/c/{sid}/verify/check", json={"code": bad}, headers=h(link))) == (422, "code_wrong")
    assert detail(client.post(f"/api/c/{sid}/verify/check", json={"code": good}, headers=h(link))) == (410, "code_expired")


def test_code_ends_after_ten_minutes(env, client, box, clock):  # noqa: F811
    sid, link = make(env)
    client.post(f"/api/c/{sid}/verify/send", headers=h(link))
    clock[0] += 601
    assert detail(client.post(f"/api/c/{sid}/verify/check", json={"code": last_code(box)}, headers=h(link))) == (410, "code_expired")


def test_sends_are_spaced_and_capped(env, client, box, clock):  # noqa: F811
    sid, link = make(env)

    def send():
        return client.post(f"/api/c/{sid}/verify/send", headers=h(link))
    assert send().status_code == 200
    assert detail(send()) == (429, "code_wait")
    for _ in range(4):
        clock[0] += 61
        assert send().status_code == 200
    clock[0] += 61
    assert detail(send()) == (429, "code_limit") and len(box) == 5
    clock[0] += 3600
    assert send().status_code == 200


def test_mail_failure_is_told(env, client, box, monkeypatch):  # noqa: F811
    sid, link = make(env)
    monkeypatch.setattr(mail, "send", lambda *a, **k: "failed: x")
    assert detail(client.post(f"/api/c/{sid}/verify/send", headers=h(link))) == (503, "code_mail_failed")


def test_reschedule_needs_no_code_but_hides_the_name(env, client, box):  # noqa: F811
    sid, link = make(env)
    r = client.get(f"/api/c/{sid}/reschedule", headers=h(link))
    assert r.status_code == 200 and "Lan" not in r.text and "Dev" not in r.text


def test_a_moved_phase_asks_again(env, client, box):  # noqa: F811
    sid, link = make(env)
    token = let_in(client, box, sid, link)
    with env.db_session() as d:
        s = d.get(PhaseSession, sid)
        s.link_version += 1
        fresh = security.candidate_token(sid, s.case_id, s.link_version)
    assert detail(client.get(f"/api/c/{sid}", headers=h(token))) == (410, "link_replaced")
    assert client.get(f"/api/c/{sid}", headers=h(fresh)).json()["verify_required"] is True
    assert client.post(f"/api/c/{sid}/verify/send", headers=h(fresh)).status_code == 200  # no wait left over


def test_closed_phase_needs_no_code(env, client, box):  # noqa: F811
    sid, link = make(env, status="done")
    assert client.get(f"/api/c/{sid}", headers=h(link)).json()["status"] == "done"
    assert detail(client.post(f"/api/c/{sid}/verify/send", headers=h(link))) == (409, "phase_done")


def test_candidate_without_an_address_works_as_before(env, client, box):  # noqa: F811
    sid, link = make(env, email=None)
    assert client.get(f"/api/c/{sid}", headers=h(link)).json()["candidate_name"] == "Lan"


# ─── HR's code ───────────────────────────────────────────────────────────────

def hr(env):  # noqa: F811
    with env.db_session() as d:
        u = User(email="hr@x.io", password_hash="h")
        d.add(u)
        d.flush()
        return h(security.hr_token(u.id, "h"))


def test_hr_reads_a_code_out(env, client, box):  # noqa: F811
    sid, link = make(env)
    client.post(f"/api/c/{sid}/verify/send", headers=h(link))
    assert detail(client.post(f"/api/sessions/{sid}/entry-code", json={}, headers=h(link))) == (403, "hr_only")
    r = client.post(f"/api/sessions/{sid}/entry-code", json={}, headers=hr(env))
    assert re.fullmatch(r"\d{6}", r.json()["code"]) and len(box) == 1  # nothing mailed
    assert client.post(f"/api/c/{sid}/verify/check", json={"code": r.json()["code"]}, headers=h(link)).status_code == 200
    with env.db_session() as d:
        assert [a.action for a in d.query(Activity) if a.action == "entry_code"] == ["entry_code"]


# ─── interviewers ────────────────────────────────────────────────────────────

def invited(env, sid, email="boss@x.io"):  # noqa: F811
    with env.db_session() as d:
        p = Participant(session_id=sid, email=email, label=None if email else "Lead")
        d.add(p)
        d.flush()
        sv.rotate_invite(p, d.get(PhaseSession, sid))
        return p.id, sv.invite_token(p)


def test_interviewer_needs_a_code(env, client, box, clock):  # noqa: F811
    sid, _ = make(env, type_="interview", status="in_progress")
    pid, inv = invited(env, sid)
    r = client.post(f"/api/room/{sid}/invite-info", json={"invite_token": inv})
    assert r.json() == {"verify_required": True, "email": "b***@x.io"}
    assert detail(client.post(f"/api/room/{sid}/join", json={"name": "B", "invite_token": inv})) == (403, "verify_required")

    def verify():
        assert client.post(f"/api/room/{sid}/verify/send", json={"invite_token": inv}).status_code == 200
        r = client.post(f"/api/room/{sid}/verify/check", json={"invite_token": inv, "code": last_code(box)})
        dev = r.json()["device"]
        assert client.post(f"/api/room/{sid}/invite-info", json={"invite_token": inv, "device": dev}).json()["candidate_name"] == "Lan"
        return client.post(f"/api/room/{sid}/join", json={"name": "B", "invite_token": inv, "device": dev}).json()["token"]
    first = verify()
    assert client.get(f"/api/room/{sid}", headers=h(first)).status_code == 200
    clock[0] += 61
    second = verify()
    assert client.get(f"/api/room/{sid}", headers=h(second)).status_code == 200
    assert detail(client.get(f"/api/room/{sid}", headers=h(first))) == (409, "device_replaced")


def test_open_link_and_hr_need_no_code(env, client, box):  # noqa: F811
    sid, _ = make(env, type_="interview", status="in_progress")
    _, inv = invited(env, sid, email=None)
    t = client.post(f"/api/room/{sid}/join", json={"name": "B", "invite_token": inv}).json()["token"]
    assert client.get(f"/api/room/{sid}", headers=h(t)).status_code == 200
    t = client.post(f"/api/room/{sid}/join", json={"name": "HR"}, headers=hr(env)).json()["token"]
    assert client.get(f"/api/room/{sid}", headers=h(t)).status_code == 200


def test_a_code_opens_only_its_own_link(env, client, box):  # noqa: F811
    sid, link = make(env, type_="interview")
    _, inv = invited(env, sid)
    client.post(f"/api/room/{sid}/verify/send", json={"invite_token": inv})
    assert detail(client.post(f"/api/c/{sid}/verify/check", json={"code": last_code(box)}, headers=h(link))) == (410, "code_expired")


# ─── review findings ─────────────────────────────────────────────────────────

def test_interviewer_can_verify_while_the_phase_is_graded(env, client, box):  # noqa: F811
    sid, link = make(env, type_="interview", status="evaluating")
    _, inv = invited(env, sid)
    assert client.post(f"/api/room/{sid}/verify/send", json={"invite_token": inv}).status_code == 200
    assert client.post(f"/api/room/{sid}/verify/check", json={"invite_token": inv, "code": last_code(box)}).status_code == 200
    assert detail(client.post(f"/api/c/{sid}/verify/send", headers=h(link))) == (409, "phase_evaluating")


def test_a_corrected_address_starts_over(env, client, box):  # noqa: F811
    sid, link = make(env, email="wrong@x.io")
    token = let_in(client, box, sid, link)
    client.post(f"/api/sessions/{sid}/entry-code", json={}, headers=hr(env))
    with env.db_session() as d:
        d.get(PhaseSession, sid).case.candidate_email = "right@x.io"
    assert detail(client.get(f"/api/c/{sid}/oa", headers=h(token))) == (409, "device_replaced")
    assert detail(client.post(f"/api/c/{sid}/verify/check", json={"code": last_code(box)}, headers=h(link))) == (410, "code_expired")
    assert client.post(f"/api/c/{sid}/verify/send", headers=h(link)).status_code == 200 and box[-1][0] == "right@x.io"


def test_a_code_does_not_outlive_its_link(env, client, box):  # noqa: F811
    sid, link = make(env)
    let_in(client, box, sid, link)
    code = client.post(f"/api/sessions/{sid}/entry-code", json={}, headers=hr(env)).json()["code"]
    with env.db_session() as d:
        s = d.get(PhaseSession, sid)
        s.link_version += 1
        fresh = security.candidate_token(sid, s.case_id, s.link_version)
        assert entry_code.entry_dict(s, "candidate", "lan.nguyen@x.io") == {"verified": False, "devices": 0}
    assert detail(client.post(f"/api/c/{sid}/verify/check", json={"code": code}, headers=h(fresh))) == (410, "code_expired")


def test_link_holder_cannot_undo_hr_code(env, client, box, clock):  # noqa: F811
    sid, link = make(env)
    client.post(f"/api/c/{sid}/verify/send", headers=h(link))
    code = client.post(f"/api/sessions/{sid}/entry-code", json={}, headers=hr(env)).json()["code"]
    assert detail(client.post(f"/api/c/{sid}/verify/send", headers=h(link))) == (429, "code_wait")
    clock[0] += 61
    assert client.post(f"/api/c/{sid}/verify/send", headers=h(link)).status_code == 200
    bad = next(c for c in ("000000", "111111", "222222") if c not in (code, last_code(box)))
    for _ in range(6):
        client.post(f"/api/c/{sid}/verify/check", json={"code": bad}, headers=h(link))
    assert client.post(f"/api/c/{sid}/verify/check", json={"code": code}, headers=h(link)).status_code == 200


def test_mails_per_link_have_a_total_cap(env, client, box, clock):  # noqa: F811
    sid, link = make(env)
    for _ in range(entry_code.MAX_PER_LINK):
        clock[0] += 721
        assert client.post(f"/api/c/{sid}/verify/send", headers=h(link)).status_code == 200
    clock[0] += 3601
    assert detail(client.post(f"/api/c/{sid}/verify/send", headers=h(link))) == (429, "code_limit")
    assert client.post(f"/api/sessions/{sid}/entry-code", json={}, headers=hr(env)).status_code == 200


def test_a_failed_mail_uses_up_nothing(env, client, box, monkeypatch):  # noqa: F811
    sid, link = make(env)
    monkeypatch.setattr(mail, "send", lambda *a, **k: "failed: x")
    for _ in range(7):
        assert detail(client.post(f"/api/c/{sid}/verify/send", headers=h(link))) == (503, "code_mail_failed")


def test_code_is_not_in_the_subject(env, client, box):  # noqa: F811
    sid, link = make(env)
    client.post(f"/api/c/{sid}/verify/send", headers=h(link))
    assert last_code(box) not in box[-1][1]  # mail.send logs subjects when SMTP is off


def test_reschedule_hides_the_open_request_text(env, client, box):  # noqa: F811
    sid, link = make(env)
    with env.db_session() as d:
        d.add(RescheduleRequest(session_id=sid, reason="surgery on Monday", proposed=[], availability_text="after the clinic"))
    r = client.get(f"/api/c/{sid}/reschedule", headers=h(link))
    assert r.json()["open_request"]["id"] and "surgery" not in r.text and "clinic" not in r.text
    assert "surgery" in client.get(f"/api/c/{sid}/reschedule", headers=h(let_in(client, box, sid, link))).text
