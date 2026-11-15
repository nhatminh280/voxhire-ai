"""What runs after a session ends (SOW-13 §5.5, P10).

Owned by the `ai` slice: (human-led: ``transcript_service.build``) →
the evaluator input for the session's kind → ai-services
``/api/v1/reports/session`` → ``report`` v2 → ``COMPLETED`` → the
``report_ready`` event. Called by ``_end_session`` (every session) and by the
OA submit.

Evaluator input per kind:

* OA — ``oa_state.result`` + the snapshotted items (quiz questions with
  right / wrong, coding tasks with the final code);
* AI-led screening — the ``answers`` rows: question + transcript, follow-ups
  (``<qid>#f1``) grouped under their question, unanswered script questions
  included (the single-session flow without answers: its conversation);
* human-led (screening / technical) — the speaker-labelled transcript, the
  notepad, the interviewer's notes (+ the question script for a screening);
* always — the integrity summary + the first events (evidence for a human).

Robust and idempotent: any failure still completes the session with a
fallback report (and logs why); a session that already has its report, or
was canceled, is left alone; a second call while one runs returns at once.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Awaitable, Callable
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.common.enums import InterviewStatus, SessionMode, SessionType
from app.common.language import normalize_language
from app.databases.session import SessionLocal
from app.models.answer import Answer
from app.models.interview import Interview
from app.models.session import InterviewSession
from app.services import (
    integrity_service,
    report_client,
    report_v2,
    snapshot_service,
    transcript_service,
)

logger = logging.getLogger(__name__)

READY_EVENT = "report_ready"  # the SSE event the old evaluation flow sent too
MAX_EVENTS = 20  # integrity events sent to the evaluator (the summary has every count)
MAX_STATEMENT = 1500
FOLLOWUP_MARK = "#f"  # "<qid>#f1" is the follow-up of question <qid> (SOW-13 P5)
VOICE_KINDS = frozenset({"intro", "qa", "behavioral", "closing"})
# An answer whose live STT failed and that batch STT has not filled yet (task 3.15).
NO_TRANSCRIPT = "[transcript unavailable: speech-to-text failed, not the candidate's fault]"

Notify = Callable[[str, str], Awaitable[None]]
SessionFactory = Callable[[], AsyncSession]

_running: set[uuid.UUID] = set()  # sessions whose job runs in this process


async def _default_notify(key: str, event: str) -> None:
    # Imported here: the API package imports this service, not the other way round.
    from app.api.interviews._shared import _notify_event

    await _notify_event(key, event)


async def run(
    session_id: uuid.UUID,
    *,
    session_factory: SessionFactory | None = None,
    notify: Notify | None = None,
) -> None:
    """Finish one ended session in the background (never raises).

    ``session_factory`` opens DB sessions (default ``SessionLocal``);
    ``notify(key, event)`` pushes ``report_ready`` to the session's SSE
    subscribers and the case's (default: the interviews API registry).
    """
    if session_id in _running:
        return
    factory = session_factory or SessionLocal
    tell = notify or _default_notify
    _running.add(session_id)
    try:
        await _run(session_id, factory, tell)
    except Exception:  # a session must never stay EVALUATING over a bug
        logger.exception("post-session job failed for session %s: fallback report", session_id)
        await _complete_with_fallback(session_id, factory, tell)
    finally:
        _running.discard(session_id)


def _wants_report(target: InterviewSession) -> bool:
    """Canceled / draft sessions get none; a completed one keeps the report it has."""
    if target.status in (InterviewStatus.CANCELED, InterviewStatus.DRAFT):
        return False
    return not (target.status == InterviewStatus.COMPLETED and target.report)


async def _load(
    db: AsyncSession, session_id: uuid.UUID
) -> tuple[Interview | None, InterviewSession | None]:
    """The case and the session, the case's live fields bound to that session."""
    target = await db.get(InterviewSession, session_id)
    if target is None:
        return None, None
    interview = await db.get(Interview, target.interview_id)
    if interview is None:
        return None, None
    interview.bind_session(target)
    return interview, target


async def _run(session_id: uuid.UUID, factory: SessionFactory, notify: Notify) -> None:
    async with factory() as db:
        target = await db.get(InterviewSession, session_id)
        if target is None:
            logger.error("post-session: session %s not found", session_id)
            return
        if not _wants_report(target):
            return
        human = target.mode == SessionMode.HUMAN_LED
    built: list | None = None
    if human:
        try:
            built = await transcript_service.build(session_id)
        except Exception:  # evaluate without a transcript rather than not at all
            logger.exception("post-session: the transcript of session %s failed", session_id)
    async with factory() as db:
        interview, target = await _load(db, session_id)
        if target is None:
            return
        payload = await evaluator_input(db, interview, target, transcript=built)
    try:
        evaluation = await report_client.session_report(payload)
    except Exception as exc:  # noqa: BLE001 - ai-services down / bad answer: the fallback
        logger.warning("post-session: evaluation of session %s unavailable (%s: %s); fallback",
                       session_id, type(exc).__name__, str(exc)[:200])
        evaluation = report_v2.fallback_evaluation(payload)
    await _store(session_id, factory, notify, report_v2.build_report(evaluation, payload))


async def _store(session_id: uuid.UUID, factory: SessionFactory, notify: Notify,
                 report: dict) -> None:
    async with factory() as db:
        target = await db.get(InterviewSession, session_id)
        if target is None or not _wants_report(target):
            return  # canceled meanwhile, or another run stored it first
        target.report = report
        target.status = InterviewStatus.COMPLETED
        await db.commit()
        case_id = target.interview_id
    for key in dict.fromkeys((str(session_id), str(case_id))):  # the session's page and the case's
        try:
            await notify(key, READY_EVENT)
        except Exception:  # a missed push must not undo the report
            logger.exception("post-session: %s notification for %s failed", READY_EVENT, key)


async def _complete_with_fallback(session_id: uuid.UUID, factory: SessionFactory,
                                  notify: Notify) -> None:
    """Last resort after an unexpected error: COMPLETED with the fallback report."""
    try:
        async with factory() as db:
            interview, target = await _load(db, session_id)
            if target is None or not _wants_report(target):
                return
            payload: dict[str, Any] = {
                "session_type": target.type, "mode": target.mode,
                "language": normalize_language(interview.language),
                "position": interview.position or "",
                "candidate_name": interview.candidate_name or "Candidate",
                "integrity": {"total": 0, "counts": {}, "unsupported": []},
            }
            if target.type == SessionType.OA:
                payload["oa"] = {"result": (target.oa_state or {}).get("result")
                                 or _legacy_result(target)}
            try:
                payload["integrity"] = await integrity_service.summary(db, session_id)
            except Exception:  # the counts are a bonus here
                logger.exception("post-session: integrity summary of %s failed", session_id)
        report = report_v2.build_report(report_v2.fallback_evaluation(payload), payload)
        await _store(session_id, factory, notify, report)
    except Exception:  # nothing more can be done; the log says why
        logger.exception("post-session: session %s could not be completed", session_id)


# --- the evaluator input ---------------------------------------------------------------------


async def evaluator_input(
    db: AsyncSession,
    interview: Interview,
    target: InterviewSession,
    *,
    transcript: list | None = None,
) -> dict:
    """The ai-services ``/reports/session`` body for ``target`` (see the module docstring)."""
    integrity = await integrity_service.summary(db, target.id)
    events = (await integrity_service.events(db, target.id))[:MAX_EVENTS]
    payload: dict[str, Any] = {
        "session_type": target.type,
        "mode": target.mode,
        "language": normalize_language(interview.language),
        "position": interview.position or "",
        "candidate_name": interview.candidate_name or "Candidate",
        "integrity": {**integrity, "events": [_event_brief(e) for e in events]},
    }
    if target.type == SessionType.OA:
        payload["oa"] = oa_input(target)
    elif target.mode == SessionMode.AI_LED:
        qa = await qa_input(db, target)
        if qa:
            payload["qa"] = qa
        elif target.conversation_history:  # the single-session flow keeps no answers rows
            payload["transcript"] = history_lines(target.conversation_history)
    else:
        payload["transcript"] = transcript_lines(target.transcript or transcript or [])
        payload["notepad"] = notepad_input(target.notepad)
        payload["notes"] = (target.interviewer_notes or "").strip() or None
        if target.type == SessionType.SCREENING:
            payload["questions"] = await script_questions(db, interview, target)
    return payload


def _event_brief(event: dict) -> dict:
    return {"kind": event.get("kind"), "severity": event.get("severity"),
            "duration_s": event.get("duration_s"), "detail": (event.get("detail") or "")[:200]}


def script(snapshot: dict | None) -> list[tuple[str, str]]:
    """(question id, text) of a snapshot's spoken questions — the Orchestrator's ids
    (``"<phase id>:<index>"`` over the questions that have a text)."""
    if not isinstance(snapshot, dict) or snapshot.get("legacy"):
        return []
    out: list[tuple[str, str]] = []
    for phase in snapshot.get("phases") or []:
        if phase.get("kind") not in VOICE_KINDS:
            continue
        qset = (phase.get("resolved") or {}).get("question_set") or {}
        texts = [q.get("text") for q in qset.get("questions") or []
                 if isinstance(q, dict) and q.get("text")]
        out += [(f"{phase.get('id')}:{i}", text) for i, text in enumerate(texts)]
    return out


def _answer_text(row: Answer) -> str:
    text = (row.transcript or "").strip()
    if not text and row.transcript_status == "pending_offline":
        return NO_TRANSCRIPT
    return text


def _joined(texts: list[str]) -> str:
    """Several attempts at one question (a re-read after a drop) read as one answer."""
    return " … ".join(t for t in texts if t)


async def qa_input(db: AsyncSession, target: InterviewSession) -> list[dict]:
    """The AI-led answers, one item per question in script order, follow-ups under their
    question; script questions never answered come with an empty answer."""
    rows = (await db.scalars(
        select(Answer)
        .where(Answer.session_id == target.id)
        .order_by(Answer.t_question_start, Answer.created_at)
    )).all()
    entries: dict[str, dict] = {}
    for row in rows:
        base_id, mark, _ = row.question_ref.partition(FOLLOWUP_MARK)
        entry = entries.setdefault(base_id, {"question": "", "answers": [], "followups": {}})
        if mark:
            follow = entry["followups"].setdefault(
                row.question_ref, {"question": row.question_text, "answers": []})
            follow["answers"].append(_answer_text(row))
        else:
            entry["question"] = entry["question"] or row.question_text
            entry["answers"].append(_answer_text(row))
    planned = script(target.snapshot)
    texts = dict(planned)
    order = [qid for qid, _ in planned] + [qid for qid in entries if qid not in texts]
    out = []
    for qid in order:
        entry = entries.get(qid)
        if entry is None:
            out.append({"question": texts[qid], "answer": "", "followups": []})
            continue
        out.append({
            "question": entry["question"] or texts.get(qid, ""),
            "answer": _joined(entry["answers"]),
            "followups": [{"question": f["question"], "answer": _joined(f["answers"])}
                          for f in entry["followups"].values()],
        })
    return out


def history_lines(history: list) -> list[dict]:
    """The single-session flow's conversation as transcript lines."""
    speakers = {"candidate": "candidate", "agent": "interviewer", "assistant": "interviewer"}
    return [{"speaker": speakers.get(str(turn.get("role")), str(turn.get("role") or "")),
             "text": str(turn.get("content") or "").strip()}
            for turn in history
            if isinstance(turn, dict) and str(turn.get("content") or "").strip()]


def transcript_lines(rows: list) -> list[dict]:
    """``[{speaker, name, t, start_s, end_s, text}]`` → evaluator lines; times become seconds
    from the first segment when every row has a server time ``t``."""
    rows = [r for r in rows if isinstance(r, dict) and str(r.get("text") or "").strip()]
    times = [r.get("t") for r in rows]
    numeric = bool(rows) and all(
        isinstance(t, int | float) and not isinstance(t, bool) for t in times)
    t0 = min(times) if numeric else None
    return [{"speaker": str(r.get("speaker") or ""), "name": r.get("name"),
             "text": str(r["text"]).strip(),
             "start_s": (r["t"] - t0) if t0 is not None else r.get("start_s")}
            for r in rows]


def notepad_input(notepad: dict | None) -> dict | None:
    """The phase-3 notepad (final text + the problem on screen), when anything was written."""
    pad = notepad or {}
    if not str(pad.get("text") or "").strip():
        return None
    problem = pad.get("problem") if isinstance(pad.get("problem"), dict) else None
    return {"text": str(pad["text"]),
            "problem": {"title": problem.get("title"),
                        "statement": str(problem.get("statement") or "")[:MAX_STATEMENT]}
            if problem else None}


async def script_questions(db: AsyncSession, interview: Interview,
                           target: InterviewSession) -> list[str]:
    """A human-led screening's question script: its snapshot, else its structure resolved
    now (read only — nothing is stored)."""
    snapshot = target.snapshot
    if (not isinstance(snapshot, dict) or snapshot.get("legacy")) and target.structure:
        try:
            snapshot = await snapshot_service.build_snapshot(db, interview)
        except Exception:  # the script helps; its absence is not an error
            logger.exception("post-session: the script of session %s did not resolve", target.id)
            snapshot = None
    return [text for _, text in script(snapshot)]


def _oa_items(target: InterviewSession) -> list[dict]:
    """The OA's frozen items, each tagged with its phase kind (snapshot phases, else the
    ``oa_state.items`` the test page was served)."""
    items: list[dict] = []
    seen: set[str] = set()
    for phase in (target.snapshot or {}).get("phases") or []:
        for item in (phase.get("resolved") or {}).get("problems") or []:
            if isinstance(item, dict) and str(item.get("id")) not in seen:
                seen.add(str(item.get("id")))
                items.append({**item, "_phase_kind": phase.get("kind")})
    if items:
        return items
    served = (target.oa_state or {}).get("items") or {}
    if isinstance(served, dict):
        items += [{**q, "kind": "quiz"} for q in served.get("quiz") or [] if isinstance(q, dict)]
        items += [{**t, "kind": "dsa"} for t in served.get("tasks") or [] if isinstance(t, dict)]
    return items


def _legacy_result(target: InterviewSession) -> dict:
    """An old-flow OA (no ``oa_state``) keeps its result in ``assignment_result``: the quiz
    count, or the tests of each coding problem's last run, as an OA result."""
    done = target.assignment_result or {}
    if done.get("type") == "cognitive" and done.get("total"):
        correct, total = int(done.get("correct") or 0), int(done["total"])
        return {"quiz": {"correct": correct, "total": total}, "coding": [],
                "score": round(correct / total * 100)}
    runs = [p.get("last_run_result") for p in done.get("problems") or [] if isinstance(p, dict)]
    coding = [
        {"task_id": str(i), "title": f"Problem {i + 1}",
         "passed": int(run.get("tests_passed") or 0), "total": int(run["tests_total"])}
        for i, run in enumerate(runs or [done.get("last_run_result")])
        if isinstance(run, dict) and run.get("tests_total")
    ]
    if not coding:
        return {}
    passed, total = sum(c["passed"] for c in coding), sum(c["total"] for c in coding)
    return {"quiz": None, "coding": coding, "score": round(passed / total * 100)}


def _same_option(chosen: Any, key: Any) -> bool:
    try:
        return int(chosen) == int(key)
    except (TypeError, ValueError):
        return str(chosen) == str(key)


def oa_input(target: InterviewSession) -> dict:
    """The automatic result + what each quiz item asked (right / wrong / unanswered) and each
    coding task's title, statement and final code."""
    state = target.oa_state or {}
    answers = state.get("answers") if isinstance(state.get("answers"), dict) else {}
    codes = state.get("code")
    quiz, tasks = [], []
    for item in _oa_items(target):
        content = item.get("content") if isinstance(item.get("content"), dict) else {}
        item_id = str(item.get("id"))
        if (item.get("kind") or item.get("_phase_kind")) == "quiz":
            chosen, key = answers.get(item_id), content.get("answer")
            quiz.append({
                "question": content.get("question") or item.get("question")
                or item.get("statement") or item.get("title") or "",
                "topic": content.get("topic"),
                "correct": None if chosen is None or key is None else _same_option(chosen, key),
            })
        else:
            code = codes.get(item_id) if isinstance(codes, dict) else None
            tasks.append({"task_id": item_id, "title": item.get("title") or "",
                          "statement": str(item.get("statement") or "")[:MAX_STATEMENT],
                          "code": code if isinstance(code, str) else None})
    return {"result": state.get("result") or _legacy_result(target), "quiz": quiz, "tasks": tasks}
