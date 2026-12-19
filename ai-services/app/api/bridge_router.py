"""Bridge for the team backend: follow-up questions, the screening evaluation, the OA code review and question
suggestions on the AI services.

Every call carries ``X-Service-Key`` equal to ``AI_BRIDGE_KEY``. No key configured here: 503. Wrong or missing: 401.
A decision that cannot be made is still a 200 with ``kind="none"``; ``reason`` says why: ``decided`` (a real
decision, a move-on included), ``unavailable`` (timeout, LLM error) or ``unsupported_lang`` (neither
Vietnamese nor English). The backend runs its own code only when ``reason != "decided"``. Logs carry ids, kinds and counts only, never candidate words.
"""

import asyncio
import functools
import hmac
import logging
import os
import threading
import time
from uuid import uuid4
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from fastapi import APIRouter, Body, Depends, Header, HTTPException, Response
from pydantic import BaseModel, Field

from app.agents.bridge.code_review import CodeReviewIn, review_team_oa
from app.agents.bridge.evaluate import evaluate_team_ctx
from app.agents.bridge.followup import FollowupDecision, decide_followup
from app.agents.bridge.rank import compare_for_request, rank_for_request
from app.agents.bridge.suggest import MAX_ID_CHARS, suggest_for_session
from app.agents.planning.suggest import SuggestedQuestion, SuggestRequest
from app.agents.ranking.models import CompareRequest, CompareResponse, RankRequest, RankResponse
from app.config import settings
from app.proctor.risk import assess
from app.proctor.risk_models import RiskRequest, RiskResult
from app.proctor.video.analyze import AnalyzeRequest, AnalyzeResult
from app.proctor.video.pool import AnalyzePool, PoolFailure

logger = logging.getLogger(__name__)

# The candidate waits for this answer; the backend's own timeout is 6 s
FOLLOWUP_TIMEOUT_S = 4.5
# The backend's own timeout for the screening grade is 180 s (a background job); a 503 before that lets it fall back
EVALUATE_TIMEOUT_S = 170.0
# Its own small pool: a grade of up to ~3 minutes must never queue a 4.5 s follow-up behind it on the default executor
_EVALUATE_POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix="bridge-evaluate")
# The OA code review (#78) runs after the OA report is written (a background job); the backend waits 120 s, every
# review call ends 100 s after submit (agents/bridge/code_review.py), so a 503 comes before the backend gives up.
CODE_REVIEW_TIMEOUT_S = 110.0
# Its own pool: a review must never queue behind a screening grade, nor hold the follow-ups' default executor
_CODE_REVIEW_POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix="bridge-code-review")
# HR waits for the suggestion. Every model call is bounded by SUGGEST_DEADLINE_S counted from the request's arrival
# (queue time included, see agents/bridge/suggest.py): a request that queued runs shorter, never past it, and a thread
# left after a 503 ends by itself within seconds. SUGGEST_TIMEOUT_S (the route's own cap) sits 5 s above for the parse
# and the hand-off; the backend waits 40 s.
SUGGEST_DEADLINE_S = 30.0
SUGGEST_TIMEOUT_S = 35.0
# Its own pool: a 30 s suggestion must not hold the default executor that the 4.5 s follow-up runs on. 4 workers: a few
# HRs (or one HR double-clicking) at once never queue; under heavier load the deadline above keeps the wait bounded.
_SUGGEST_POOL = ThreadPoolExecutor(max_workers=4, thread_name_prefix="bridge-suggest")
# Ranking a batch: every model call is bounded by RANK_DEADLINE_S counted from the request's arrival; the route's own cap
# sits 10 s above for the hand-off, below the backend's 180 s. A comparison is two candidates: a short deadline.
RANK_DEADLINE_S = 150.0
RANK_TIMEOUT_S = 160.0
COMPARE_DEADLINE_S = 40.0
COMPARE_TIMEOUT_S = 45.0
# Its own pool: a batch of up to ~2 minutes must not hold the follow-up's default executor nor a screening grade.
_RANK_POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix="bridge-rank")
_COMPARE_POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix="bridge-compare")  # a comparison never queues behind a batch


class _Gate:
    """At most ``limit`` requests of a kind in flight (those running plus those queued): the next one is told `busy` at
    once instead of waiting behind a batch for minutes."""

    def __init__(self, limit: int):
        self._limit, self._n, self._lock = limit, 0, threading.Lock()

    def enter(self) -> bool:
        with self._lock:
            if self._n >= self._limit:
                return False
            self._n += 1
            return True

    def leave(self) -> None:
        with self._lock:
            self._n -= 1


_RANK_GATE = _Gate(4)  # 2 running + 2 queued
_COMPARE_GATE = _Gate(4)


async def _run_gated(pool: ThreadPoolExecutor, gate: _Gate, timeout_s: float, fn, *args):
    """Run ``fn`` in ``pool`` and wait for it at most ``timeout_s``. The gate is entered here and left when the work really
    ends (also when it was cancelled before it started), not when the route stops waiting: a thread that outlives its
    request keeps its place. Raises ``HTTPException`` 503 `busy` when the gate is full."""
    if not gate.enter():
        raise HTTPException(status_code=503, detail="busy")
    try:
        job = pool.submit(fn, *args)
    except BaseException:
        gate.leave()
        raise
    job.add_done_callback(lambda _f: gate.leave())
    return await asyncio.wait_for(asyncio.wrap_future(job), timeout_s)
# One server check of a proctored phase. Its time budget (queue time included) scales with the video:
# clamp(120 + 0.35 x video seconds, 300, 2700) s; ~0.15 s per video second was measured on 2 pinned CPUs (8.8 s per
# minute), so 0.35 leaves room for a slower server CPU and the OA audio pass. Since the D-FINE-S phone model (30/11) it is
# ~0.27 s on two physical cores (16.2 s per minute, i5-13500HX) and ~0.46 s on two hyper-threads of one core: the
# headroom is small; measure on the real server (README "Đổi model điện thoại"). The backend computes the same budget
# from the parts, sends it as `budget_s` and waits 60 s longer, so the route answers 503 before the backend gives up.
BUDGET_BASE_S = 120.0
BUDGET_PER_VIDEO_S = 0.35
BUDGET_MIN_S = 300.0
BUDGET_MAX_S = 2700.0
# A phase's integrity log above this many events is refused with 413 (Claude chọn): a real session has a few dozen
MAX_INTEGRITY_EVENTS = 2000
_POOL: AnalyzePool | None = None


def _analyze_pool() -> AnalyzePool:
    """The one worker process of this ai-services instance (created on first use)."""
    global _POOL
    if _POOL is None:
        voice = settings.proctor_voice_model if settings.proctor_voice_check else ""
        _POOL = AnalyzePool(model_dir=settings.proctor_vision_model_dir, voice_model=voice)
    return _POOL


def analyze_budget_s(req: AnalyzeRequest) -> float:
    """The request's whole time budget in seconds: the backend's `budget_s` if sent, else computed from the parts'
    durations; either way clamped to [BUDGET_MIN_S, BUDGET_MAX_S]."""
    if req.budget_s is not None:
        budget = float(req.budget_s)
    else:
        video_s = sum(max(0.0, p.ended_at - p.started_at) for p in req.parts)
        budget = BUDGET_BASE_S + BUDGET_PER_VIDEO_S * video_s
    return min(BUDGET_MAX_S, max(BUDGET_MIN_S, budget))


def close_analyze_pool() -> None:
    """Stop the worker process of the proctor-analyze route, if one was started (app shutdown)."""
    global _POOL
    pool, _POOL = _POOL, None
    if pool is not None:
        pool.close()


def require_bridge_key(x_service_key: str | None = Header(None)) -> None:
    """503 when the bridge has no key here, 401 when the caller's key is missing or wrong."""
    expected = settings.ai_bridge_key
    if not expected:
        raise HTTPException(status_code=503, detail="bridge_not_configured")
    given = x_service_key or ""
    if not hmac.compare_digest(given.encode("utf-8"), expected.encode("utf-8")):
        raise HTTPException(status_code=401, detail="bad_service_key")


router = APIRouter(prefix="/api/v1/bridge", tags=["bridge"], dependencies=[Depends(require_bridge_key)])


class BridgeQuestion(BaseModel):
    """The main question; the backend sends more keys (est_minutes, followup), which are ignored."""

    id: str
    text: str
    expected: str | None = None
    tag: str | None = None


class FollowupIn(BaseModel):
    question: BridgeQuestion
    answer: str
    lang: str  # required: a missing language must not pass as Vietnamese
    position: str | None = None  # the role being hired, for the model's context


@router.post("/followup", response_model=FollowupDecision)
async def followup(body: FollowupIn) -> FollowupDecision:
    """One follow-up decision for the answer; on any failure or timeout ``kind="none"`` with ``reason="unavailable"``
    (never 5xx). ``reason`` is ``decided`` for every real decision, ``unsupported_lang`` for a session neither vi nor en."""
    question: dict[str, Any] = body.question.model_dump()
    try:
        decision = await asyncio.wait_for(
            asyncio.to_thread(decide_followup, question, body.answer, body.lang, position=body.position),
            FOLLOWUP_TIMEOUT_S)
        logger.info("bridge followup: question=%s kind=%s answer_words=%d", body.question.id, decision.kind,
                    len(body.answer.split()))
        return decision
    except asyncio.TimeoutError:
        logger.warning("bridge followup: timeout question=%s", body.question.id)
    except Exception as exc:  # noqa: BLE001 - the backend falls back on none
        logger.warning("bridge followup: failed question=%s error=%s", body.question.id, type(exc).__name__)
    return FollowupDecision(reason="unavailable")


@router.post("/evaluate", response_model=None)
async def evaluate(ctx: dict[str, Any] = Body(...)) -> Any:
    """The team-shaped screening report, graded by the Inspector. The body is the backend's evidence ctx.

    200 with the report; 204 when the backend should grade it itself (not a screening, no questions, nothing said, or the mock LLM provider);
    503 on any failure or timeout (the backend falls back). Logs carry the error type only, never candidate words."""
    try:
        job = functools.partial(evaluate_team_ctx, ctx, submitted_at=time.monotonic())  # the wait for a worker counts
        report = await asyncio.wait_for(asyncio.get_running_loop().run_in_executor(_EVALUATE_POOL, job),
                                        EVALUATE_TIMEOUT_S)
    except asyncio.TimeoutError:
        logger.warning("bridge evaluate: timeout")
        raise HTTPException(status_code=503, detail="inspector_unavailable") from None
    except Exception as exc:  # noqa: BLE001 - the backend falls back on 503
        logger.warning("bridge evaluate: failed error=%s", type(exc).__name__)
        raise HTTPException(status_code=503, detail="inspector_unavailable") from None
    if report is None:
        return Response(status_code=204)
    return report


@router.post("/code-review", response_model=None)
async def code_review(body: CodeReviewIn) -> Any:
    """The Inspector's review of each OA coding task with code (#78); it never changes a score.

    200 ``{"prompt_version", "reviews": [...]}`` (a task whose review failed is left out); 204 when there is nothing to
    review (no task with code, ``ORCH_CODE_REVIEW`` off, or the mock LLM provider); 503 on any failure or timeout (the
    report stays without a review). Logs carry the error type only, never code."""
    try:
        job = functools.partial(review_team_oa, body, submitted_at=time.monotonic())  # the wait for a worker counts
        result = await asyncio.wait_for(asyncio.get_running_loop().run_in_executor(_CODE_REVIEW_POOL, job),
                                        CODE_REVIEW_TIMEOUT_S)
    except asyncio.TimeoutError:
        logger.warning("bridge code review: timeout")
        raise HTTPException(status_code=503, detail="code_review_unavailable") from None
    except Exception as exc:  # noqa: BLE001 - the report stays without a review
        logger.warning("bridge code review: failed error=%s", type(exc).__name__)
        raise HTTPException(status_code=503, detail="code_review_unavailable") from None
    if result is None:
        return Response(status_code=204)
    return result


class SuggestQuestionsIn(SuggestRequest):
    """`SuggestRequest` plus the session id (it only names the call in the log)."""

    session_id: str = Field(max_length=100)


class SuggestQuestionsOut(BaseModel):
    questions: list[SuggestedQuestion]


@router.post("/suggest-questions", response_model=SuggestQuestionsOut)
async def suggest_questions_route(body: SuggestQuestionsIn) -> SuggestQuestionsOut:
    """3 technical (`qa`) and 2 behavioral questions for the P2 editor, from the CV and JD, each in the shape the
    backend stores (no `id`): `{text, tag, expected, competency, must_ask: false, followup: "auto", est_minutes: 3}`
    (a suggestion is not must-ask until HR ticks it; user decision 03/12).
    Body: `{session_id, position, jd, cv, language ("vi"|"en"), level?, existing: [text]}`; `existing` questions are not
    repeated. Fewer than five questions can come back (checks drop duplicates and empty ones).

    200 `{questions}`; 422 (`need_jd_or_cv`) when `jd` and `cv` are both empty or only whitespace (no model call; the
    backend already checks this, so it is a second guard); 503 (`suggest_unavailable`) on any failure, no question left, after `SUGGEST_TIMEOUT_S`, and always
    under `LLM_PROVIDER=mock` (no paid call from a mock stack, like `/evaluate`). Limits (422 above): `session_id` 100 chars, `position` 200, `jd`/`cv` 100000 chars each, `language` and `level` 20 chars,
    `existing` 40 items of 1000 chars.
    Logs carry ids, counts and the error type only, never CV, JD or question text."""
    if not (body.jd.strip() or body.cv.strip()):
        logger.info("bridge suggest: no jd or cv session=%s", body.session_id[:MAX_ID_CHARS])
        raise HTTPException(status_code=422, detail="need_jd_or_cv")
    deadline = time.monotonic() + SUGGEST_DEADLINE_S
    try:
        questions = await asyncio.wait_for(
            asyncio.get_running_loop().run_in_executor(
                _SUGGEST_POOL, suggest_for_session, body.session_id, body, deadline),
            SUGGEST_TIMEOUT_S)
    except asyncio.TimeoutError:
        logger.warning("bridge suggest: timeout session=%s", body.session_id[:MAX_ID_CHARS])
        raise HTTPException(status_code=503, detail="suggest_unavailable") from None
    except Exception as exc:  # noqa: BLE001 - the backend answers 503 and HR types by hand
        logger.warning("bridge suggest: failed session=%s error=%s", body.session_id[:MAX_ID_CHARS], type(exc).__name__)
        raise HTTPException(status_code=503, detail="suggest_unavailable") from None
    if not questions:
        raise HTTPException(status_code=503, detail="suggest_unavailable")
    return SuggestQuestionsOut(questions=questions)


@router.post("/rank-candidates", response_model=RankResponse)
async def rank_candidates_route(body: RankRequest) -> RankResponse:
    """Rank one batch (the candidates of a position) after their interview scores. The model only reads each CV (school
    found and masked first, then fit and skill evidence, every quote checked against the CV); the code scores and orders.
    It is a suggestion: nothing is stored or changed here.

    Body: `{jd: {position, text, must_have?, language}, criteria?: {weights, school, custom}, candidates: [{candidate_id,
    cv_text, oa: {score}, interview: {score, stage, columns?, grader?}, hr_note?}]}`; scores are 0-100 or null.
    200 `{ranking, meta}`; 422 on a bad body (duplicate `candidate_id`, more than 200 candidates, negative weights...);
    503 (`ranking_unavailable`) on any failure, after `RANK_TIMEOUT_S`, when more than 30% of the CV reads failed, and
    always under `LLM_PROVIDER=mock` (no paid call from a mock stack); 503 (`busy`) at once when 4 batches are already in flight. Logs carry ids, counts and the error type only."""
    deadline = time.monotonic() + RANK_DEADLINE_S
    try:
        result = await _run_gated(_RANK_POOL, _RANK_GATE, RANK_TIMEOUT_S, rank_for_request, body, deadline, uuid4().hex[:8])
    except HTTPException:
        raise
    except asyncio.TimeoutError:
        logger.warning("bridge rank: timeout candidates=%d", len(body.candidates))
        raise HTTPException(status_code=503, detail="ranking_unavailable") from None
    except Exception as exc:  # noqa: BLE001 - the backend keeps its score-based list
        logger.warning("bridge rank: failed error=%s", type(exc).__name__)
        raise HTTPException(status_code=503, detail="ranking_unavailable") from None
    if result is None:
        raise HTTPException(status_code=503, detail="ranking_unavailable")
    return result


@router.post("/compare-candidates", response_model=CompareResponse)
async def compare_candidates_route(body: CompareRequest) -> CompareResponse:
    """Compare two candidates with the same reading and score as the ranking: the winner is the higher score (`tie`
    when the gap is under 3 points), so a comparison never disagrees with the ranking. Body: `{jd, criteria?, a, b}` (the
    candidates shaped as in `/rank-candidates`). 200 `{winner, components, reasons, confidence, flags}`; 422 on a bad
    body (same ids); 503 (`ranking_unavailable`) on any failure or under `LLM_PROVIDER=mock`."""
    deadline = time.monotonic() + COMPARE_DEADLINE_S
    try:
        result = await _run_gated(_COMPARE_POOL, _COMPARE_GATE, COMPARE_TIMEOUT_S, compare_for_request, body, deadline,
                                  uuid4().hex[:8])
    except HTTPException:
        raise
    except asyncio.TimeoutError:
        logger.warning("bridge compare: timeout")
        raise HTTPException(status_code=503, detail="ranking_unavailable") from None
    except Exception as exc:  # noqa: BLE001
        logger.warning("bridge compare: failed error=%s", type(exc).__name__)
        raise HTTPException(status_code=503, detail="ranking_unavailable") from None
    if result is None:
        raise HTTPException(status_code=503, detail="ranking_unavailable")
    return result


def _bad_part_path(path: str) -> bool:
    """A part path must be a plain relative path: no empty, NUL, absolute, drive, backslash or `..` segment."""
    if not path or "\0" in path or "\\" in path or path.startswith("/") or (len(path) > 1 and path[1] == ":"):
        return True
    return ".." in path.split("/")


@router.post("/proctor/analyze", response_model=AnalyzeResult, responses={204: {"description": "no recording"}})
async def proctor_analyze(req: AnalyzeRequest) -> Any:
    """Server re-check of one proctored phase's recorded video (and, in OA, audio). Body: `AnalyzeRequest`; `parts[].path`
    is relative to the media volume.

    200 `AnalyzeResult`; 204 when no part file exists; 422 for a path that is absolute, has `..` or resolves outside the
    media root (checked here AND again inside `analyze_session`); 503 on any failure: detail "busy" (the worker stayed
    taken for the whole budget) or "timeout" (the analysis ran out of time after waiting in the queue; the backend
    retries both later), "too_slow" (it got the worker with at least 90 % of the budget left and still ran out of time:
    not retried), "proctor_analyze_unavailable" for a crash of the worker or an error (the backend records "not
    checked"). The budget, queue time included, is `analyze_budget_s`. The analysis runs in one spawned worker process,
    one at a time.

    `episode_id` is stable only for the same event start (to 0.1 s): when more parts arrive, the gaze baseline can move
    and shift an event's start, which gives it a new `episode_id`. The backend must replace the earlier server events of the
    phase (`details.source = "server"`) instead of only inserting new ids. Logs carry ids, counts and timings only."""
    if any(_bad_part_path(p.path) for p in req.parts):
        raise HTTPException(status_code=422, detail="bad_part_path")
    if not settings.proctor_media_root:
        raise HTTPException(status_code=503, detail="media_root_not_configured")
    root = os.path.realpath(settings.proctor_media_root)
    present = 0
    for p in req.parts:
        full = os.path.realpath(os.path.join(root, p.path))
        if os.path.commonpath([root, full]) != root:
            raise HTTPException(status_code=422, detail="bad_part_path")
        present += os.path.isfile(full)
    if not present:
        return Response(status_code=204)
    try:
        result = await _analyze_pool().run(req, root, analyze_budget_s(req))
    except PoolFailure as exc:
        logger.warning("bridge proctor analyze: failed session=%s reason=%s", req.session_id, exc.reason)
        # "busy" (another analysis held the worker for the whole budget) and "timeout" are worth a retry later;
        # "too_slow" is told apart so the backend does not retry it
        detail = exc.reason if exc.reason in ("busy", "timeout", "too_slow") else "proctor_analyze_unavailable"
        raise HTTPException(status_code=503, detail=detail) from None
    # the speed is per analysed minute: unreadable parts are declared video the worker never had to look at
    analyzed_min = result.coverage.analyzed_s / 60
    logger.info("bridge proctor analyze: done session=%s wall_s=%.1f video_min=%.1f analyzed_s=%.1f "
                "wall_per_analyzed_min=%.1f", req.session_id, result.timing.wall_s, result.coverage.video_s / 60,
                result.coverage.analyzed_s, result.timing.wall_s / analyzed_min if analyzed_min > 0 else 0.0)
    return result


@router.post("/integrity", response_model=RiskResult)
def integrity(req: RiskRequest) -> RiskResult:
    """Risk level, reasons, findings and coverage of one phase from the backend's stored integrity events. Body:
    `RiskRequest` (times are epoch seconds; extra keys are ignored; no candidate name or media). Pure and fast: no model,
    no file, no LLM. Also called DURING phases 1 and 3 (ended_at = now, server_checking) to alert HR once: `alert` is
    non-empty only at level "high" (docs/orchestrator/thiet-ke-canh-bao-hr.md).

    200 `RiskResult`; 422 for a malformed body; 413 (`too_many_events`) above `MAX_INTEGRITY_EVENTS` events. Logs carry
    the phase, counts and the level only, never an event's `details`."""
    if len(req.events) > MAX_INTEGRITY_EVENTS:
        logger.warning("bridge integrity: too many events phase=%s events=%d", req.phase, len(req.events))
        raise HTTPException(status_code=413, detail="too_many_events")
    result = assess(req)
    logger.info("bridge integrity: phase=%s events=%d level=%s provisional=%s findings=%d", req.phase, len(req.events),
                result.level, result.provisional, len(result.findings))
    return result
