"""AI candidate ranking per position (#89): a suggestion for the HR overview's "top candidates" panel (phase 1), HR's
criteria per position, the full stored ranking and the A/B compare (phase 2).

  GET /api/recommendations?position=&k=  ─▶ answer(): the last stored run of the position, never the AI itself
        │ inputs changed (hash) and no job running
        ▼
  _start() ─▶ run_job() thread ─▶ build_request() ─▶ ai-services POST /api/v1/bridge/rank-candidates
                                                     ─▶ activity_log "recommendation_run" | "recommendation_failed"

A batch is the cases of one position, keyed like the frontend does it (trim, collapse whitespace, lowercase, "-" when
empty), with the frontend's rule (src/hr/recommend.js `eligible`): an open case without a failed round, or a closed one
hired; and at least one scored round. No table of its own: each run is an activity_log row (detail = position, input
hash, criteria sent, the AI's ranking and meta), and the latest one of a position is its stored result. HR's criteria
are activity_log rows too ("ranking_criteria", the latest one of a position applies); they are part of the request, so
new criteria make the stored run stale and start a job. A compare ("recommendation_compare") is logged the same way.

The request carries no personal data: candidate_id is the case id, and the CV goes without the candidate's name, any
e-mail address and any phone number. Integrity data is not sent. Ranking never writes a decision or a status.
"""
import hashlib
import json
import logging
import re
import threading
import time
import unicodedata

from sqlalchemy import select
from sqlalchemy.orm import selectinload

from . import config, evaluator
from . import services as sv
from .entities import Activity, Case, PhaseSession, log, now

logger = logging.getLogger("recommend")

RANK_PATH = "/rank-candidates"
COMPARE_PATH = "/compare-candidates"
COMPARE_BRIDGE_TIMEOUT = 60.0  # seconds: ai-services gives up at 45 s (COMPARE_TIMEOUT_S)
RANK_BRIDGE_TIMEOUT = 200.0   # seconds: ai-services gives up at 160 s (RANK_TIMEOUT_S); a batch of 100 takes tens of s
FAILED_BACKOFF_S = 15 * 60    # the same inputs are not sent again by themselves this long after a failed run
MAX_PASSES = 3                # AI calls of one job: inputs that change during a call are read once more after it
MAX_CANDIDATES = 200          # ai-services limits (agents/ranking/models.py)
MAX_CV_CHARS = 50_000
MAX_JD_CHARS = 100_000
MAX_NOTE_CHARS = 2000
MAX_POSITION_CHARS = 200
CRITERIA = {"school": {"enabled": False}, "custom": {"enabled": False}}  # no criteria saved: the AI's defaults
# what CRITERIA means, shown to HR (ai-services agents/ranking/models.py)
DEFAULTS = {"weights": {"interview": 0.55, "oa": 0.2, "cv_fit": 0.25},
            "school": {"enabled": False, "top_schools": [], "boost": 0.04},
            "custom": {"enabled": False, "text": "", "boost": 0.05}}
META_KEYS = ("weights_used", "school_applied", "grader_versions", "warnings", "must_have", "must_have_source")
INTERVIEW_TYPES = ("screening", "interview")

_lock = threading.Lock()
_active: set[str] = set()     # positions whose job runs
_again: set[str] = set()      # asked while it ran: the job checks the inputs once more before it stops
_failed: dict[str, tuple[str, float]] = {}  # position -> (input hash, monotonic time) of its last failed run
_clock = time.monotonic


def _reset():
    """Forget the in-memory job state (tests)."""
    with _lock:
        _active.clear()
        _again.clear()
        _failed.clear()


def ai_on() -> bool:
    return bool(config.AI_SERVICES_URL and config.AI_BRIDGE_KEY)


# ─── the batch ───

def position_key(text: str | None) -> str:
    return " ".join(str(text or "").split()).lower() or "-"


def _score(s: PhaseSession) -> float | None:
    v = (s.report or {}).get("score")
    if isinstance(v, bool) or not isinstance(v, (int, float)) or v != v:
        return None
    return float(min(100.0, max(0.0, v)))


def _eligible(c: Case) -> bool:
    if c.completed_at:
        open_ok = c.final_decision == "hire"
    else:
        open_ok = not any(s.hr_decision == "fail" for s in c.sessions)
    return open_ok and any(_score(s) is not None for s in c.sessions)


def _top(c: Case) -> PhaseSession | None:
    """The furthest scored round (what the case list shows and the panel sorts by)."""
    scored = [s for s in c.sessions if _score(s) is not None]
    return max(scored, key=lambda s: s.order) if scored else None


def batch(db, key: str) -> list[Case]:
    """The eligible cases of a position, furthest round / best score / earliest first, at most MAX_CANDIDATES."""
    cases = db.scalars(select(Case).options(selectinload(Case.sessions), selectinload(Case.candidate))).all()
    out = [c for c in cases if position_key(c.position) == key and _eligible(c)]
    out.sort(key=lambda c: (-_top(c).order, -_score(_top(c)), c.created_at))
    if len(out) > MAX_CANDIDATES:
        logger.info("ranking %s: %d cases, the first %d are sent", key, len(out), MAX_CANDIDATES)
    return out[:MAX_CANDIDATES]


# ─── the request ───

_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
# 9 to 13 digits with spaces, dots, dashes or brackets between them (a year range such as "2021 - 2024" has only 8)
_PHONE = re.compile(r"(?<![\w])\+?\(?\d(?:[\s.\-()]{0,2}\d){8,12}(?![\w])")


def _fold(s: str) -> str:
    s = unicodedata.normalize("NFKD", s.replace("đ", "d").replace("Đ", "D"))
    return "".join(ch for ch in s if not unicodedata.combining(ch))


def scrub(text: str | None, names: list[str]) -> str:
    """The CV without the given names (as written or without accents, any case and spacing), e-mails and phones."""
    out = unicodedata.normalize("NFC", text or "")
    for n in {v for name in names if name and name.strip() for v in (name, _fold(name))}:
        parts = [re.escape(p) for p in unicodedata.normalize("NFC", n).split()]
        out = re.sub(r"(?<!\w)" + r"\s+".join(parts) + r"(?!\w)", "[name]", out, flags=re.IGNORECASE)
    out = _EMAIL.sub("[email]", out)
    return _PHONE.sub("[phone]", out)


def _grader(rep: dict) -> dict | None:
    m, p = rep.get("model"), rep.get("prompt_version")
    if isinstance(m, str) and isinstance(p, str) and m and p and "unknown" not in (m, p):
        return {"model": m, "prompt_version": p}
    return None


def _last_talk(c: Case) -> PhaseSession | None:
    talks = [s for s in c.sessions if s.type in INTERVIEW_TYPES and _score(s) is not None]
    return max(talks, key=lambda s: s.order) if talks else None


def _candidate(c: Case) -> dict:
    oa = next((s for s in c.sessions if s.type == "oa" and _score(s) is not None), None)
    last = _last_talk(c)
    interview = {"score": None}
    if last is not None:
        interview = {"score": _score(last), "stage": last.order}
        g = _grader(last.report or {})
        if g:
            interview["grader"] = g
    names = [c.candidate_name, c.candidate.full_name if c.candidate else None]
    return {"candidate_id": c.id, "cv_text": scrub(c.cv_text, names)[:MAX_CV_CHARS],
            "oa": {"score": _score(oa) if oa else None}, "interview": interview,
            "hr_note": scrub(last.hr_evaluation, names)[:MAX_NOTE_CHARS] if last is not None else ""}


def _jd(cases: list[Case]) -> dict:
    """The batch's JD: the one of the latest case that has one."""
    with_jd = [c for c in cases if (c.jd_text or "").strip()]
    src = max(with_jd or cases, key=lambda c: c.created_at)
    return {"position": (src.position or "")[:MAX_POSITION_CHARS], "text": (src.jd_text or "")[:MAX_JD_CHARS],
            "language": src.language if src.language in ("en", "vi") else "en"}


def build_request(cases: list[Case], criteria: dict = CRITERIA) -> dict:
    """The /rank-candidates body of a batch."""
    return {"jd": _jd(cases), "criteria": criteria, "candidates": [_candidate(c) for c in cases]}


def input_hash(req: dict) -> str:
    return hashlib.sha256(json.dumps(req, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


# ─── criteria ───

def _criteria_row(db, key: str) -> Activity | None:
    return db.scalars(select(Activity).where(Activity.action == "ranking_criteria",
                                             Activity.detail["position"].as_string() == key)
                      .order_by(Activity.at.desc()).limit(1)).first()


def criteria_of(db, key: str) -> dict:
    """The criteria the position's ranking is asked with: the latest saved, else CRITERIA."""
    row = _criteria_row(db, key)
    return row.detail["criteria"] if row else CRITERIA


def _shown(criteria: dict | None) -> dict | None:
    return DEFAULTS if criteria == CRITERIA else criteria


def criteria_view(db, key: str) -> dict:
    row = _criteria_row(db, key)
    crit = row.detail["criteria"] if row else CRITERIA
    return {"position": key, "criteria": _shown(crit), "defaults": DEFAULTS, "is_default": crit == CRITERIA,
            "updated_at": sv.iso(row.at) if row else None, "updated_by": row.actor if row else None}


def save_criteria(db, key: str, criteria: dict, actor: str) -> bool:
    """Store HR's criteria (validated by the route) and rank again with them. The defaults are stored as CRITERIA, so
    going back to them asks the AI exactly as before. True when a job runs."""
    log(db, "ranking_criteria", actor=actor, position=key, criteria=CRITERIA if criteria == DEFAULTS else criteria)
    db.commit()
    return request(key, actor=actor)


# ─── stored runs ───

def latest_run(db, key: str) -> Activity | None:
    return db.scalars(select(Activity).where(Activity.action == "recommendation_run",
                                             Activity.detail["position"].as_string() == key)
                      .order_by(Activity.at.desc()).limit(1)).first()


def _usable(data: dict | None, ids: set[str]) -> list[dict]:
    """The ranking entries of an AI answer that name a sent case and carry a score, best first."""
    rows = (data or {}).get("ranking")
    if not isinstance(rows, list):
        return []
    ok = [r for r in rows if isinstance(r, dict) and r.get("candidate_id") in ids
          and isinstance(r.get("score_100"), (int, float)) and not isinstance(r.get("score_100"), bool)]
    return sorted(ok, key=lambda r: r.get("rank") if isinstance(r.get("rank"), int) else 10**6)


def _item(r: dict) -> dict:
    ex = r.get("explanation") if isinstance(r.get("explanation"), dict) else {}
    reasons = [ex.get("one_line")] + list(ex.get("details") or [])
    return {"case_id": r["candidate_id"], "score": round(r["score_100"]),
            "reasons": [x for x in reasons if isinstance(x, str) and x.strip()],
            "flags": [x for x in r.get("flags") or [] if isinstance(x, str)],
            "missing_must_have": [x for x in r.get("missing_must_have") or [] if isinstance(x, str)]}


# ─── the job ───

def _start(key: str, actor: str = "system", force: bool = False) -> None:
    threading.Thread(target=run_job, args=(key, actor, force), daemon=True).start()


def _current_hash(key: str) -> str | None:
    with sv.db_session() as db:
        cases = batch(db, key)
        return input_hash(build_request(cases, criteria_of(db, key))) if cases else None


def request(key: str, actor: str = "system", force: bool = False, h: str | None = None) -> bool:
    """Start the position's job unless one runs (it then checks the inputs once more). Without `force`, inputs (hash
    `h`, read when not given) that failed less than FAILED_BACKOFF_S ago are not sent again. True when a job runs or
    was started."""
    if not ai_on():
        return False
    if not force:
        h = h or _current_hash(key)
        f = _failed.get(key)
        if f and f[0] == h and _clock() - f[1] < FAILED_BACKOFF_S:
            return False
    with _lock:
        if key in _active:
            _again.add(key)
            return True
        _active.add(key)
    try:
        _start(key, actor, force)
    except Exception:
        with _lock:
            _active.discard(key)
        raise
    return True


def running(key: str) -> bool:
    with _lock:
        return key in _active


def run_job(key: str, actor: str = "system", force: bool = False) -> None:
    """Rank the position when its inputs differ from the stored run (or `force`). Loops while the inputs change under
    it, at most MAX_PASSES AI calls. A failure is logged and remembered (FAILED_BACKOFF_S)."""
    with _lock:
        _active.add(key)
    calls = 0
    try:
        while True:
            with sv.db_session() as db:
                cases = batch(db, key)
                req = build_request(cases, criteria_of(db, key)) if cases else None
                h = input_hash(req) if req else None
                last = latest_run(db, key)
                fresh = last is not None and last.detail.get("input_hash") == h
            if req is None or (fresh and not force) or calls >= MAX_PASSES:
                with _lock:
                    if key in _again and calls < MAX_PASSES:
                        _again.discard(key)
                        continue
                    _again.discard(key)
                    return
            force = False
            calls += 1
            data, slow, detail = evaluator._bridge_detail(RANK_PATH, req, RANK_BRIDGE_TIMEOUT)
            rows = _usable(data, {c["candidate_id"] for c in req["candidates"]})
            with sv.db_session() as db:
                if rows:
                    meta = data.get("meta") if isinstance(data.get("meta"), dict) else {}
                    log(db, "recommendation_run", actor=actor, position=key, input_hash=h, computed_at=sv.iso(now()),
                        criteria=req["criteria"], grader_versions=meta.get("grader_versions") or [],
                        ranking=rows, meta=meta)
                else:
                    reason = detail or ("timeout" if slow else "unavailable")
                    log(db, "recommendation_failed", actor=actor, position=key, input_hash=h, reason=reason)
            if not rows:
                _failed[key] = (h, _clock())
                logger.warning("ranking %s failed (%s)", key, detail or ("timeout" if slow else "unavailable"))
                with _lock:
                    asked = key in _again
                    _again.discard(key)
                if asked and _current_hash(key) != h:  # the inputs changed during the call: try those
                    continue
                return
            _failed.pop(key, None)
            sv.events.publish("recommendations_ready", position=key)
    except Exception:  # noqa: BLE001 — the panel keeps its score list
        logger.exception("ranking %s failed", key)
    finally:
        with _lock:
            _active.discard(key)


# ─── the answer ───

class NoAnswer(Exception):
    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status, self.detail = status, detail


def _stored(db, key: str) -> tuple[Activity, list[dict], dict]:
    """The latest run of a position, its entries for cases still in the batch, and the criteria now applying. Starts a
    job when the inputs changed. Raises NoAnswer (non-2xx: the panel keeps its score list) when no entry is usable."""
    cases = batch(db, key)
    if not cases:
        raise NoAnswer(404, "no_candidates")
    crit = criteria_of(db, key)
    h = input_hash(build_request(cases, crit))
    last = latest_run(db, key)
    stale = last is None or last.detail.get("input_hash") != h
    if stale and ai_on():
        request(key, h=h)
    ids = {c.id for c in cases}
    rows = [r for r in (last.detail.get("ranking") or [] if last else [])
            if isinstance(r, dict) and r.get("candidate_id") in ids]
    if not rows:
        if last is None and not ai_on():
            raise NoAnswer(503, "ai_off")
        if last is None:
            raise NoAnswer(503, "recommendations_pending" if running(key) else "recommendations_unavailable")
        raise NoAnswer(404, "no_ranked_candidates")
    return last, rows, crit


def answer(db, key: str, k: int = 5) -> dict:
    """The stored ranking of a position for the overview panel: the best `k` cases still in its batch."""
    last, rows, _ = _stored(db, key)
    return {"position": key, "items": [_item(r) for r in rows[:k]], "computed_at": last.detail.get("computed_at"),
            "pending": running(key)}


def _dict(v) -> dict:
    return v if isinstance(v, dict) else {}


def _full_item(r: dict, rank: int, ids: set[str]) -> dict:
    ex = _dict(r.get("explanation"))
    meets = r.get("meets_must_have")
    return {**_item(r), "rank": rank, "components": _dict(r.get("components")),
            "cv_fit": {"score": _dict(r.get("cv_fit")).get("score"),
                       "skills": [x for x in _dict(r.get("cv_fit")).get("skills") or [] if isinstance(x, dict)]},
            "explanation": {"one_line": ex.get("one_line") if isinstance(ex.get("one_line"), str) else "",
                            "details": [x for x in ex.get("details") or [] if isinstance(x, str)]},
            "near_tie_with": [x for x in r.get("near_tie_with") or [] if x in ids],
            "meets_must_have": meets if isinstance(meets, bool) else None}


def ranking(db, key: str) -> dict:
    """The whole stored ranking of a position with every field of the AI's answer, for the ranking page."""
    last, rows, crit = _stored(db, key)
    ids = {r["candidate_id"] for r in rows}
    meta = _dict(last.detail.get("meta"))
    return {"position": key, "items": [_full_item(r, i + 1, ids) for i, r in enumerate(rows)],
            "meta": {k: meta.get(k) for k in META_KEYS}, "criteria": _shown(last.detail.get("criteria")),
            "criteria_changed": last.detail.get("criteria") != crit,
            "computed_at": last.detail.get("computed_at"), "pending": running(key)}


# ─── the compare ───

def _reading(r: dict) -> dict:
    """What a ranking entry already read for a candidate, as /compare-candidates takes it (`stored`)."""
    comp, fit = _dict(r.get("components")), _dict(r.get("cv_fit"))
    return {"cv_fit": fit.get("score"), "school_boost": comp.get("school_boost") or 0.0,
            "custom_boost": comp.get("custom_boost") or 0.0,
            "skills": [x for x in fit.get("skills") or [] if isinstance(x, dict)]}


def compare(db, key: str, case_a: str, case_b: str, actor: str = "hr") -> dict:
    """Compare two cases of a position with its criteria. The latest run's readings go with them while it was made with
    the current inputs (then the AI reads no CV and the comparison agrees with the ranking). Logged; never stored as a
    decision. Raises NoAnswer."""
    if case_a == case_b:
        raise NoAnswer(422, "same_case")
    if not ai_on():
        raise NoAnswer(503, "ai_off")
    cases = batch(db, key)
    by = {c.id: c for c in cases}
    if case_a not in by or case_b not in by:
        raise NoAnswer(404, "case_not_in_batch")
    crit = criteria_of(db, key)
    last = latest_run(db, key)
    fresh = last is not None and last.detail.get("input_hash") == input_hash(build_request(cases, crit))
    rows = {r.get("candidate_id"): r for r in (last.detail.get("ranking") or [] if fresh else []) if isinstance(r, dict)}
    a, b = _candidate(by[case_a]), _candidate(by[case_b])
    for cand in (a, b):
        if cand["candidate_id"] in rows:
            cand["stored"] = _reading(rows[cand["candidate_id"]])
    stages = [t.order for t in map(_last_talk, cases) if t is not None]
    req = {"jd": _jd(cases), "criteria": crit, "a": a, "b": b, "final_stage": max(stages) if stages else None}
    db.rollback()  # no transaction stays open during the AI call
    data, _, detail = evaluator._bridge_detail(COMPARE_PATH, req, COMPARE_BRIDGE_TIMEOUT)
    if not data or data.get("winner") not in ("A", "B", "tie"):
        raise NoAnswer(503, "busy" if detail == "busy" else "ranking_unavailable")
    result = {"winner": data["winner"], "components": _dict(data.get("components")),
              "reasons": [x for x in data.get("reasons") or [] if isinstance(x, str)],
              "confidence": data.get("confidence") if data.get("confidence") in ("high", "medium", "low") else "low",
              "flags": _dict(data.get("flags")), "missing_must_have": _dict(data.get("missing_must_have")),
              "stored": "stored" in a and "stored" in b}
    log(db, "recommendation_compare", actor=actor, position=key, case_a=case_a, case_b=case_b, criteria=crit,
        result=result)
    db.commit()
    return result
