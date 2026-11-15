"""Reports v2 (SOW-13 P10): the stored shapes, the backend's own fallbacks, the roll-up input.

``session.report`` = ``{version: 2, score, overall_score, max_score, verdict_hint, summary,
interview_summary, strengths, concerns, items, integrity_note, integrity, oa?, session_type,
mode, candidate_name, position, source, generated_at}``. ``overall_score`` / ``max_score`` /
``interview_summary`` keep the old report views working (they read v1 keys).

The fallbacks here cover ai-services being unreachable; ai-services covers
an LLM failure with its own. Integrity wording follows SOW-04: "N moments
flagged for review", never a verdict.
"""

from __future__ import annotations

import math
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.common.language import normalize_language
from app.models.interview import Interview
from app.services import integrity_service

REPORT_VERSION = 2
MAX_SCORE = 100
UNAVAILABLE = "AI evaluation unavailable"
PASS_AT, BORDERLINE_AT = 70, 50
_PHASE_LABELS = {"oa": "OA", "screening": "Screening", "technical": "Interview"}


def now_iso() -> str:
    return datetime.now(UTC).isoformat()


def clamp_score(value: Any) -> int | None:
    """A 0-100 integer, or None for anything that is not a finite number."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    if math.isnan(value) or math.isinf(value):
        return None
    return round(min(100.0, max(0.0, float(value))))


def verdict_for(score: int | None) -> str:
    if score is None:
        return "borderline"  # not scored: a person decides
    return "pass" if score >= PASS_AT else "borderline" if score >= BORDERLINE_AT else "fail"


def integrity_note(integrity: dict, language: str | None) -> str:
    """"N moments flagged for review (kind ×n)" — evidence for a person, never a verdict."""
    counts = {k: n for k, n in (integrity.get("counts") or {}).items() if n}
    total = max(int(integrity.get("total") or 0), sum(counts.values()))
    kinds = ", ".join(f"{k.replace('_', ' ')} ×{n}" for k, n in sorted(counts.items()))
    if normalize_language(language) == "vi":
        if not total:
            return "Không có thời điểm nào được đánh dấu để xem lại."
        return f"{total} thời điểm được đánh dấu để xem lại" + (f" ({kinds})." if kinds else ".")
    if not total:
        return "No moments were flagged for review."
    moments = "moment" if total == 1 else "moments"
    return f"{total} {moments} flagged for review" + (f" ({kinds})." if kinds else ".")


def _oa_items(result: dict) -> list[dict]:
    items = []
    quiz = result.get("quiz") or {}
    if isinstance(quiz, dict) and quiz.get("total"):
        correct, total = int(quiz.get("correct") or 0), int(quiz["total"])
        items.append({"label": "Quiz", "score": clamp_score(correct / total * 100),
                      "comment": f"{correct}/{total} correct"})
    for task in result.get("coding") or []:
        if isinstance(task, dict) and task.get("total"):
            passed, total = int(task.get("passed") or 0), int(task["total"])
            items.append({"label": str(task.get("title") or task.get("task_id") or "Coding task"),
                          "score": clamp_score(passed / total * 100),
                          "comment": f"{passed}/{total} tests passed"})
    return items


def fallback_evaluation(payload: dict) -> dict:
    """The evaluation used when ai-services cannot answer: an OA keeps its automatic score,
    anything else is not scored ("AI evaluation unavailable")."""
    oa = payload.get("session_type") == "oa"
    result = ((payload.get("oa") or {}).get("result") or {}) if oa else {}
    score = clamp_score(result.get("score")) if oa else None
    summary = UNAVAILABLE + "."
    if score is not None:
        summary += f" The score is the automatic OA result ({score}/100)."
    return {
        "score": score, "verdict_hint": verdict_for(score), "summary": summary,
        "strengths": [], "concerns": [], "items": _oa_items(result) if oa else [],
        "integrity_note": integrity_note(payload.get("integrity") or {}, payload.get("language")),
        "source": "fallback",
    }


def build_report(evaluation: dict, payload: dict) -> dict:
    """``session.report`` version 2 from an evaluation and the input it was made from."""
    score = evaluation.get("score")
    summary = evaluation.get("summary") or ""
    integrity = payload.get("integrity") or {}
    report = {
        "version": REPORT_VERSION,
        "score": score,
        "overall_score": score,  # the old list / report views read this key (P10)
        "max_score": MAX_SCORE,  # ... and divide by this one (a v1 report was out of 5)
        "verdict_hint": evaluation.get("verdict_hint") or verdict_for(score),
        "summary": summary,
        "interview_summary": summary,  # the old report modal's key
        "strengths": list(evaluation.get("strengths") or []),
        "concerns": list(evaluation.get("concerns") or []),
        "items": list(evaluation.get("items") or []),
        "integrity_note": evaluation.get("integrity_note") or integrity_note(
            integrity, payload.get("language")),
        "integrity": {"total": integrity.get("total", 0), "counts": integrity.get("counts") or {},
                      "unsupported": integrity.get("unsupported") or []},
        "session_type": payload.get("session_type"),
        "mode": payload.get("mode"),
        "candidate_name": payload.get("candidate_name"),
        "position": payload.get("position"),
        "source": evaluation.get("source") or "ai",
        "generated_at": now_iso(),
    }
    if payload.get("session_type") == "oa":
        report["oa"] = (payload.get("oa") or {}).get("result") or {}
    return report


# --- roll-up ---------------------------------------------------------------------------------


def phase_score(report: dict | None) -> tuple[float | None, str]:
    """(score 0-100, summary) of a phase's report: v2 as is; a v1 report's ``overall_score``
    rescaled by its ``max_score`` (5 when absent)."""
    if not report:
        return None, ""
    summary = str(report.get("summary") or report.get("interview_summary") or "")
    if report.get("version") == REPORT_VERSION:
        return clamp_score(report.get("score")), summary
    overall = report.get("overall_score")
    if isinstance(overall, bool) or not isinstance(overall, int | float):
        return None, summary
    scale = report.get("max_score") or 5
    if isinstance(scale, bool) or not isinstance(scale, int | float) or scale <= 0:
        return None, summary
    return clamp_score(overall / scale * 100), summary


async def rollup_input(db: AsyncSession, interview: Interview) -> dict:
    """The roll-up request: every phase (session) of the case in order, with its AI score and
    summary, HR's evaluation and decision, and its integrity counts."""
    phases = []
    for session in interview.sessions:
        score, summary = phase_score(session.report)
        integrity = await integrity_service.summary(db, session.id)
        status = getattr(session.status, "value", session.status)
        phases.append({
            "type": session.type, "mode": session.mode, "status": status,
            "score": score, "summary": summary,
            "hr_evaluation": session.hr_evaluation, "hr_decision": session.hr_decision,
            "integrity": {"total": integrity["total"], "counts": integrity["counts"]},
        })
    return {
        "candidate": interview.candidate_name or "Candidate",
        "position": interview.position or "",
        "language": normalize_language(interview.language),
        "phases": phases,
    }


def integrity_overview(payload: dict) -> str:
    """The roll-up's integrity line, computed (never the model's): total, then per phase."""
    totals = [(p.get("type"), int((p.get("integrity") or {}).get("total") or 0))
              for p in payload.get("phases") or []]
    total = sum(n for _, n in totals)
    per_phase = ", ".join(f"{_PHASE_LABELS.get(kind, kind)} {n}" for kind, n in totals)
    if not total:
        return "No moments were flagged for review in any phase."
    moments = "moment" if total == 1 else "moments"
    return f"{total} {moments} flagged for review across the phases ({per_phase})."


def fallback_rollup(payload: dict) -> dict:
    """The roll-up used when ai-services cannot answer: no recommendation (hold)."""
    return {"summary": UNAVAILABLE + ".", "recommendation": "hold", "risks": [],
            "integrity_overview": integrity_overview(payload), "source": "fallback"}
