"""Call the Inspector (Judge) Agent in ai-services to score and build the report.

Mirrors how planning_agent.py calls ai-services: POST to the inspector, receive an
EvaluationResponse (report dict + markdown + base64 PDF). The PDF is uploaded to
object storage (reports bucket) and (report, report_path=object key) is returned
for /end to persist. Inspector error / no response → RAISE (no mock report): the
caller keeps the interview in EVALUATING (pending) so the UI waits for the real one.
"""

import base64
import logging

import httpx

from app.config import settings
from app.models.interview import Interview
from app.services import report_storage

logger = logging.getLogger(__name__)


def _to_backward_compatible(report: dict) -> dict:
    """Add the keys the frontend ReportBlock reads, keeping all the original data.

    The new ScoreCard uses ``competencies``/``summary``; the older frontend reads
    ``competency_scores``/``interview_summary``/``max_score``/``is_mock``."""
    comps = report.get("competencies") or []
    report.setdefault("max_score", 5.0)
    report["competency_scores"] = [
        {
            "competency": c.get("name"),
            "score": c.get("score"),
            "weight": c.get("weight", 0),
        }
        for c in comps
    ]
    report["interview_summary"] = report.get("summary", "")
    # Preserve the upstream marker instead of forcing it off: the real
    # inspector always sends False, while the mock provider (P4) sends True —
    # demo reports must stay identifiable in the UI and the stored data.
    report["is_mock"] = bool(report.get("is_mock", False))
    return report


async def generate_report(
    interview: Interview, proctor_events: list[dict] | None = None
) -> tuple[dict, str | None]:
    """Score + render the PDF report. Returns (report_dict, report_path).

    report_path is the PDF's object key in storage (reports bucket), for HR downloads.
    No valid Inspector response → RAISE (no mock)."""
    plan = interview.plan or {}
    payload = {
        "interview_id": str(interview.id),
        "candidate_name": interview.candidate_name or "Candidate",
        "position": interview.position or "",
        "language": interview.language or "en",  # report language chosen by HR in the UI
        "track": None,  # ai-services infers it from assignment.type
        "evaluation_brief": plan.get("evaluation_brief", ""),
        "interview_brief": plan.get("interview_brief", ""),
        # Planned question set (plan schema v2, P13): the inspector rolls it up
        # with the transcript's ask/skip tags into the deterministic coverage
        # summary. Absent on v1 plans — the report then omits the section.
        "phases": plan.get("phases"),
        "transcript": interview.conversation_history or [],
        "assignment": interview.assignment,
        "assignment_result": interview.assignment_result,
        "last_run_result": interview.last_run_result,
        "proctor_events": proctor_events or [],
    }

    try:
        # Own (wider) timeout: the inspector's tool loop takes minutes on the
        # local LLM — the global 120s budget would abandon a healthy run.
        async with httpx.AsyncClient(
            timeout=settings.inspector_request_timeout
        ) as client:
            resp = await client.post(settings.inspector_url, json=payload)
            if resp.status_code >= 400:
                # ai-services puts the real cause (its own exception) in the
                # body — raise_for_status alone would swallow it.
                logger.warning(
                    "Inspector agent error %s: %s",
                    resp.status_code,
                    resp.text[:1000],
                )
            resp.raise_for_status()
            data = resp.json()
    except Exception as exc:  # noqa: BLE001 - no mock; the caller keeps it pending
        logger.warning(
            "Inspector agent unavailable (%s); leaving interview pending.", exc
        )
        raise

    report = _to_backward_compatible(dict(data.get("report") or {}))
    report["report_markdown"] = data.get("report_markdown", "")

    pdf_b64 = data.get("pdf_base64") or ""
    report_path: str | None = None
    if pdf_b64:
        try:
            report_path = report_storage.upload_report(
                interview.id, base64.b64decode(pdf_b64)
            )
        except Exception as exc:  # noqa: BLE001 - a failed upload must not block the report
            logger.warning("could not upload report PDF to MinIO: %s", exc)

    return report, report_path
