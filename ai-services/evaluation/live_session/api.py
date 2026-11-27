"""The public-API side of a live session: create and approve an interview, read its state, end it.

Everything goes through the same HTTP API the browser uses. HR credentials come from the environment
(``VOXHIRE_HR_EMAIL`` / ``VOXHIRE_HR_PASSWORD``); when they are not set, the local test harness file
``.superpowers/test-bot/common.py`` (git-ignored) is read for them. Nothing here prints a token.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import pathlib
import re
import time

import httpx

BASE = os.environ.get("VOXHIRE_BASE", "http://localhost:5173/api/v1")
ORCH = os.environ.get("VOXHIRE_ORCH", "http://localhost:8002")
HERE = pathlib.Path(__file__).resolve().parent
FIXTURES = HERE / "fixtures"
REPO = HERE.parents[2]

# Session configs. A: the Q&A is long (10 AI questions, 30 minutes) so nine scenarios fit; no candidate
# questions, no test. B: a one-question Q&A, then the candidate's questions (S10), no test.
CONFIGS: dict[str, dict] = {
    "A": {"sections": {
        "intro": {"enabled": False},
        "technical": {"enabled": True, "ai_questions": 10, "minutes": 30},
        "behavioral": {"enabled": False},
        "candidate_questions": {"enabled": False},
        "assignment": {"enabled": False},
    }},
    "B": {"sections": {
        "intro": {"enabled": False},
        "technical": {"enabled": True, "ai_questions": 1, "minutes": 8},
        "behavioral": {"enabled": False},
        "candidate_questions": {"enabled": True, "minutes": 5,
                                "facts": ["Nhóm làm việc kết hợp: ba ngày tại văn phòng, hai ngày từ xa."]},
        "assignment": {"enabled": False},
    }},
}


def _credentials() -> tuple[str, str]:
    email, password = os.environ.get("VOXHIRE_HR_EMAIL"), os.environ.get("VOXHIRE_HR_PASSWORD")
    if email and password:
        return email, password
    try:
        text = (REPO / ".superpowers" / "test-bot" / "common.py").read_text()
        e = re.search(r'"VOXHIRE_HR_EMAIL",\s*"([^"]+)"', text)
        p = re.search(r'"VOXHIRE_HR_PASSWORD",\s*"([^"]+)"', text)
        if e and p:
            return e.group(1), p.group(1)
    except OSError:
        pass
    raise RuntimeError("set VOXHIRE_HR_EMAIL and VOXHIRE_HR_PASSWORD")


def hr_login(client: httpx.Client) -> dict:
    email, password = _credentials()
    r = client.post(f"{BASE}/auth/login", json={"email": email, "password": password})
    r.raise_for_status()
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def create_interview(kind: str) -> str:
    """Create, plan and approve one Vietnamese interview of config ``kind`` ("A" | "B"); returns its id."""
    with httpx.Client(timeout=60) as c:
        h = hr_login(c)
        r = c.post(f"{BASE}/interviews/draft", headers=h,
                   data={"jd_text": (FIXTURES / "jd-ai-engineer.md").read_text(),
                         "position": "Kỹ sư AI", "level": "junior", "interview_language": "vi",
                         "candidate_name": "Ứng viên Thử Bot",
                         "special_requirements": (FIXTURES / "special-request.txt").read_text(),
                         "config": json.dumps(CONFIGS[kind])},
                   files={"cv_file": ("cv.pdf", (FIXTURES / "cv.pdf").read_bytes(), "application/pdf")})
        r.raise_for_status()
        iid = r.json()["interview_id"]
        for _ in range(90):  # background planning
            if c.get(f"{BASE}/interviews/{iid}", headers=h).json().get("plan"):
                break
            time.sleep(2)
        else:
            raise RuntimeError(f"plan did not land for {iid}")
        r = c.post(f"{BASE}/interviews/{iid}/approve", headers=h,
                   json={"reviewed": ["questions", "script"],
                         "scheduled_at": (dt.datetime.now(dt.timezone.utc) + dt.timedelta(minutes=1)).isoformat()})
        r.raise_for_status()
        return iid


def end_interview(iid: str) -> int:
    with httpx.Client(timeout=60) as c:
        return c.post(f"{BASE}/interviews/{iid}/end", headers=hr_login(c)).status_code


def orch_state(iid: str) -> str | None:
    """The orchestrator's FSM state of the interview, None when it cannot be read."""
    try:
        r = httpx.get(f"{ORCH}/sessions/{iid}", timeout=10)
        return r.json().get("state") if r.status_code == 200 else None
    except Exception:  # noqa: BLE001
        return None
