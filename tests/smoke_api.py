"""API smoke test of the three-phase flow (stdlib only). Run: python3 tests/smoke_api.py [base]"""
import json
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, quote, urlparse

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8010"


def call(method, path, body=None, token=None, expect=200):
    req = urllib.request.Request(BASE + path, method=method, data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Content-Type": "application/json", **({"Authorization": f"Bearer {token}"} if token else {})})
    try:
        with urllib.request.urlopen(req) as r:
            code, data = r.status, r.read()
    except urllib.error.HTTPError as e:
        code, data = e.code, e.read()
    out = json.loads(data) if data else None
    assert code == expect, f"{method} {path} → {code} {out}"
    return out


def tok(url, key):
    return parse_qs(urlparse(url).query)[key][0]


hr = call("POST", "/api/auth/login", {"email": "hr@voxhire.local", "password": "voxhire123"})["token"]
call("POST", "/api/auth/register", {"email": "x@y.z", "password": "x"}, expect=404)
# One stamp for the whole case: a second boundary between create and lookup must not change the phone.
stamp = str(int(time.time()))
email = f"an.tran+{stamp}@gmail.com"
case = call("POST", "/api/cases", {"candidate": {"name": "Tran  An", "email": "  " + email.upper(), "phone": "+84 9" + stamp[-8:]},
                                   "position": "Backend Engineer", "language": "en"}, hr)
assert len(case["sessions"]) == 3, case
p1, p2, p3 = case["sessions"]
print("case", case["id"], [s["state"] for s in case["sessions"]])
# quote(): the "+" of the address would arrive as a space
look = call("GET", f"/api/candidates/lookup?email={quote(email)}&phone=09{stamp[-8:]}", token=hr)
assert look["candidates"], look
call("POST", "/api/cases", {"candidate": {"name": "Other", "email": email}, "position": "X"}, hr, expect=409)

quiz = call("GET", "/api/bank/problems?kind=quiz", token=hr)[:3]
coding = call("GET", "/api/bank/problems?kind=dsa", token=hr)
two_sum = next(c for c in coding if c["title"] == "Two Sum")
call("PUT", f"/api/sessions/{p1['id']}/structure", {"structure": {"oa": {
    "quiz": [q["ref"] for q in quiz], "coding": [two_sum["ref"]], "quiz_minutes": 5, "coding_minutes": 20,
    "weights": {"quiz": 40, "coding": 60}, "languages": ["python", "java"]}, "proctoring": "standard"}}, hr)
links = call("POST", f"/api/sessions/{p1['id']}/interviewers", {"emails": ["obs@corp.com"]}, hr)
now = datetime.now(timezone.utc)
inv = call("POST", f"/api/sessions/{p1['id']}/invite", {"scheduled_at": now.isoformat()}, hr)
ct = tok(inv["links"]["candidate_url"], "t")
call("GET", f"/api/c/{p3['id']}", token=ct, expect=403)  # a Phase 1 link cannot open Phase 3
entry = call("GET", f"/api/c/{p1['id']}", token=ct)
assert entry["window"]["open"], entry
call("POST", f"/api/c/{p1['id']}/oa/start", token=ct, expect=409)  # consent first
call("POST", f"/api/c/{p1['id']}/consent", {"accepted": True}, ct)
oa = call("POST", f"/api/c/{p1['id']}/oa/start", token=ct)
assert "answer" not in json.dumps(oa["quiz"]) and "reference_solution" not in json.dumps(oa)
for q in oa["quiz"]:
    call("PUT", f"/api/c/{p1['id']}/oa/answers", {"ref": q["ref"], "answer": 0}, ct)
import pathlib
ref = json.loads(pathlib.Path(__file__).parents[1].joinpath("data/bank/coding.json").read_text())
sol = next(i for i in ref["items"] if i["title"] == "Two Sum")["reference_solution"]["java"]
task = oa["coding"][0]
run = call("POST", f"/api/c/{p1['id']}/oa/run", {"ref": task["ref"], "language": "java", "code": sol}, ct)
print("run", run["passed"], "/", run["total"], "compile", run["compile"]["ok"])
assert run["passed"] == run["total"]
call("PUT", f"/api/c/{p1['id']}/oa/code", {"ref": task["ref"], "language": "java", "code": sol}, ct)
ev = call("POST", f"/api/room/{p1['id']}/proctor-event", {"episode_id": "e1", "kind": "tab_switch", "phase": "start",
          "client_now": time.time() * 1000, "at": time.time() * 1000 - 2000, "details": {}}, ct)
call("POST", f"/api/room/{p1['id']}/proctor-event", {"episode_id": "e1", "kind": "tab_switch", "phase": "end",
     "client_now": time.time() * 1000, "at": time.time() * 1000, "details": {}}, ct)
call("POST", f"/api/c/{p1['id']}/oa/submit", token=ct)
for _ in range(30):
    c = call("GET", f"/api/cases/{case['id']}", token=hr)
    if c["sessions"][0]["state"] == "done":
        break
    time.sleep(1)
s1 = c["sessions"][0]
print("P1", s1["state"], "score", s1["score"], s1["oa"]["result"]["coding_pct"], "integrity", s1["integrity"])
assert s1["oa"]["result"]["coding_pct"] == 100
# gate: Phase 2 needs a Pass on Phase 1
call("POST", f"/api/sessions/{p2['id']}/invite", {"scheduled_at": now.isoformat()}, hr, expect=409)
call("PUT", f"/api/sessions/{p1['id']}/evaluation", {"text": "solid", "decision": "pass"}, hr)
# Phase 2 AI mode, follow-up budget
inv2 = call("POST", f"/api/sessions/{p2['id']}/invite", {"scheduled_at": now.isoformat(), "duration_min": 40}, hr)
ct2 = tok(inv2["links"]["candidate_url"], "t")
call("POST", f"/api/c/{p2['id']}/consent", {"accepted": True}, ct2)
call("POST", f"/api/room/{p2['id']}/proctor-event", {"episode_id": "x", "kind": "tab_switch", "client_now": 0, "at": 0}, ct2, expect=409)
script = call("POST", f"/api/c/{p2['id']}/screening/start", token=ct2)
fus = 0
for q in script["questions"]:
    r = call("POST", f"/api/c/{p2['id']}/screening/answer", {"question_id": q["id"], "text": "I built a payment service in Go."}, ct2)
    if r["followup"]:
        fus += 1
        call("POST", f"/api/c/{p2['id']}/screening/answer", {"question_id": q["id"] + "#f1", "text": "For example retries with idempotency keys."}, ct2)
print("P2 follow-ups", fus, "budget", script["followups_max"])
assert fus <= script["followups_max"]
call("POST", f"/api/c/{p2['id']}/screening/end", token=ct2)
time.sleep(4)
c = call("GET", f"/api/cases/{case['id']}", token=hr)
print("P2", c["sessions"][1]["state"], c["sessions"][1]["score"])
call("PUT", f"/api/sessions/{p2['id']}/evaluation", {"text": "good intro", "decision": "pass"}, hr)
# Phase 3: reschedule request, interviewer links, limit
later = now + timedelta(days=1)
inv3 = call("POST", f"/api/sessions/{p3['id']}/invite", {"scheduled_at": later.isoformat()}, hr)
ct3 = tok(inv3["links"]["candidate_url"], "t")
rq = call("POST", f"/api/c/{p3['id']}/reschedule-requests", {"reason": "I have an exam that day", "proposed": [(now + timedelta(hours=1)).isoformat()]}, ct3)
rid = rq["open_request"]["id"]
call("PUT", f"/api/sessions/{p3['id']}/schedule", {"scheduled_at": (now - timedelta(minutes=1)).isoformat(), "request_id": rid}, hr)
call("GET", f"/api/c/{p3['id']}", token=ct3, expect=410)  # old link replaced
lk = call("POST", f"/api/sessions/{p3['id']}/interviewers", {"emails": ["minh@corp.com", "lan@corp.com", "a@corp.com", "b@corp.com"]}, hr)
call("POST", f"/api/sessions/{p3['id']}/interviewers", {"emails": ["e@corp.com"]}, hr, expect=422)
iv = lk["interviewers"]
call("DELETE", f"/api/sessions/{p3['id']}/interviewers/{iv[3]['id']}", token=hr)
call("POST", f"/api/room/{p3['id']}/join", {"name": "B", "invite_token": tok(iv[3]["url"], "i")}, expect=403)
j = call("POST", f"/api/room/{p3['id']}/join", {"name": "Minh", "invite_token": tok(iv[0]["url"], "i")})
it = j["token"]
links3 = call("GET", f"/api/sessions/{p3['id']}/links", token=hr)
ct3 = tok(links3["candidate_url"], "t")
call("POST", f"/api/c/{p3['id']}/consent", {"accepted": True}, ct3)
lkt = call("POST", f"/api/room/{p3['id']}/livekit", token=ct3)
print("livekit", lkt["url"])
call("POST", f"/api/room/{p3['id']}/segments", {"kind": "qa", "present": ["Minh"]}, it)
call("POST", f"/api/room/{p3['id']}/transcript", {"text": "Tell me about yourself"}, it)
call("POST", f"/api/room/{p3['id']}/transcript", {"text": "I am a backend engineer with five years of experience"}, ct3)
call("POST", f"/api/room/{p3['id']}/segments", {"problem_ref": two_sum["ref"], "present": ["Minh"]}, it)
call("PUT", f"/api/room/{p3['id']}/notes", {"text": "good communication"}, it)
call("GET", f"/api/room/{p3['id']}/notes", token=ct3, expect=403)
call("PUT", f"/api/room/{p3['id']}/scorecard", {"ratings": {"communication": 4, "problem_solving": 5}, "recommendation": "yes"}, it)
call("POST", f"/api/room/{p3['id']}/end", token=it)
time.sleep(7)
rep = call("GET", f"/api/cases/{case['id']}/report", token=hr)
print("P3", rep["phases"][2]["state"], "stations", len(rep["phases"][2]["report"]["stations"]), "rollup", rep["rollup_status"])
call("POST", f"/api/cases/{case['id']}/decision", {"decision": "hire"}, hr)
prev = call("GET", f"/api/cases/{case['id']}/outcome-mail?decision=hire", token=hr)
done = call("POST", f"/api/cases/{case['id']}/complete", {"decision": "hire", "subject": prev["subject"], "body": prev["body"]}, hr)
call("POST", f"/api/cases/{case['id']}/complete", {"decision": "hire"}, hr, expect=409)
print("complete", done["mail_status"])
print("SMOKE OK")
