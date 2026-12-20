"""A scripted stand-in for ``LlmClient`` and small request builders for the ranking tests (no network)."""

from __future__ import annotations

import re
import threading
import time
from typing import Any

from app.agents.ranking.models import CandidateIn, Criteria, Jd, RankRequest
from app.agents.ranking.reading import ExtractRead, FitRead, SchoolRead
from app.agents.ranking.jd_skills import JdSkills
from app.agents.ranking.refine import PairRead

_ID = re.compile(r"-(s|f|x|p|j)-(.+)$")


class FakeClient:
    """Answers by candidate id (taken from the call's ``interview_id``). ``fail`` holds ``(kind, id)`` pairs that raise."""

    def __init__(self, schools=None, fits=None, extracts=None, fail=(), flaky=(), pairs=None, jd_must_have=(), delay=0.0):
        self.schools, self.fits, self.extracts = schools or {}, fits or {}, extracts or {}
        self.jd_must_have = list(jd_must_have)  # what the JD reading answers
        self.pairs = pairs or {}  # (a, b) -> 'A' | 'B' | 'tie'; default: the higher fit wins
        self.fail, self.flaky = set(fail), set(flaky)  # flaky: raises once, then answers
        self.calls: list[tuple[str, str, str, str]] = []  # agent, kind, candidate id, user message
        self.timeouts: list[float | None] = []
        self.delay = delay  # seconds each call takes (to test that the work runs side by side)
        self._lock = threading.Lock()

    def call(self, agent: str, messages: list[dict[str, Any]], result_type: type, *, interview_id: str | None = None):
        kind, cid = _ID.search(interview_id or "").groups()
        with self._lock:
            self.calls.append((agent, kind, cid, messages[-1]["content"]))
        if self.delay:
            time.sleep(self.delay)
        if (kind, cid) in self.fail:
            raise RuntimeError("boom")
        with self._lock:
            if (kind, cid) in self.flaky:
                self.flaky.discard((kind, cid))
                raise RuntimeError("once")
        if kind == "j":
            return JdSkills(must_have=self.jd_must_have)
        if kind == "p":
            a, b = cid.split("__")
            w = self.pairs.get((a, b))
            if w is None:
                fa, fb = self.fits.get(a, 50), self.fits.get(b, 50)
                w = "A" if fa > fb else "B" if fb > fa else "tie"
            return PairRead(winner=w)
        if kind == "s":
            return self.schools.get(cid, SchoolRead())
        if kind == "f":
            return FitRead(fit=self.fits.get(cid, 50))
        return self.extracts.get(cid, ExtractRead())

    def call_with_record(self, agent, messages, result_type, *, interview_id=None, timeout_s=None, **_kw):
        """What ``LlmClient`` has and the deadline guard uses; ``timeout_s`` is remembered for the tests."""
        self.timeouts.append(timeout_s)
        return self.call(agent, messages, result_type, interview_id=interview_id), None

    def user_texts(self, kind: str) -> list[str]:
        return [t for _a, k, _c, t in self.calls if k == kind]


def cv(school_line: str = "University of Nowhere, BSc Computer Science, 2018", extra: str = "") -> str:
    return (
        "Experience\nBackend developer at Acme, 3 years. Built the booking API with FastAPI and PostgreSQL on Docker.\n"
        f"Education\n{school_line}\nSkills\nPython, FastAPI, PostgreSQL, Docker\n{extra}"
    )


def cand(cid: str, *, interview=70.0, oa=70.0, stage=3, cv_text=None, grader=None) -> CandidateIn:
    return CandidateIn.model_validate({
        "candidate_id": cid, "cv_text": cv() if cv_text is None else cv_text,
        "oa": {"score": oa}, "interview": {"score": interview, "stage": stage, "grader": grader},
    })


def request(cands, *, jd=None, criteria=None) -> RankRequest:
    return RankRequest(
        jd=Jd.model_validate(jd or {"position": "Backend", "text": "Backend role", "must_have": ["FastAPI", "PostgreSQL"], "language": "en"}),
        criteria=Criteria.model_validate(criteria or {}), candidates=cands,
    )
