"""Evaluation-report routes: the JSON report fetch and the PDF download."""

from uuid import UUID

from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Request,
    Response,
    status,
)
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user
from app.api.interviews._shared import _get_or_404
from app.databases.session import get_session
from app.models.user import User
from app.schemas.interview import ReportResponse
from app.services import (
    activity_log_service,
    report_storage,
)

router = APIRouter(prefix="/interviews", tags=["interviews"])


@router.get(
    "/{interview_id}/report",
    response_model=ReportResponse,
    summary="Fetch the evaluation report",
)
async def get_report(
    request: Request,
    interview_id: UUID,
    session: AsyncSession = Depends(get_session),
    current_user: User = Depends(get_current_user),
) -> ReportResponse:
    interview = await _get_or_404(session, interview_id)
    if interview.created_by is not None and interview.created_by != current_user.id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied")
    if not interview.report:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Report not generated yet. Call /end first.",
        )

    await activity_log_service.log(
        session,
        "report_viewed",
        interview_id=interview.id,
        actor_type="hr",
        ip_address=request.client.host if request.client else None,
        user_agent=request.headers.get("user-agent"),
    )
    await session.commit()

    return ReportResponse(
        interview_id=interview.id,
        status=interview.status,
        report=interview.report,
        report_path=interview.report_path,
    )


@router.get(
    "/{interview_id}/report.pdf",
    summary="Download the evaluation report as a polished PDF",
)
async def get_report_pdf(
    interview_id: UUID,
    session: AsyncSession = Depends(get_session),
    current_user: User = Depends(get_current_user),
) -> Response:
    interview = await _get_or_404(session, interview_id)
    if interview.created_by is not None and interview.created_by != current_user.id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied")
    key = interview.report_path
    if not key or not key.endswith(".pdf"):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="PDF report not available (interview not ended yet, or the report is a mock).",
        )
    try:
        pdf_bytes = report_storage.download_report(key)
    except Exception:  # noqa: BLE001 - missing object / storage error → treat as no PDF yet
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="PDF report not available (interview not ended yet, or the report is a mock).",
        )
    safe_name = (interview.candidate_name or str(interview_id)).replace(" ", "_")
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="evaluation-{safe_name}.pdf"'
        },
    )
