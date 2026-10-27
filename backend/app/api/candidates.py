from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user
from app.databases.session import get_session
from app.models.interview import Interview
from app.models.user import User
from app.schemas.candidate import CandidateProfile
from app.services import activity_log_service, recording_service, report_storage

router = APIRouter(prefix="/candidate", tags=["candidates"])


@router.get(
    "/{candidate_id}",
    response_model=CandidateProfile,
    summary="Get a candidate's full dossier (CV, report, recording, session info)",
)
async def get_candidate(
    request: Request,
    candidate_id: UUID,
    session: AsyncSession = Depends(get_session),
    current_user: User = Depends(get_current_user),
) -> CandidateProfile:
    # One interview == one candidate, so candidate_id is the interview id.
    interview = await session.get(Interview, candidate_id)
    if interview is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Candidate not found"
        )
    if interview.created_by is not None and interview.created_by != current_user.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Access denied")

    await activity_log_service.log(
        session,
        "candidate_profile_viewed",
        interview_id=interview.id,
        actor_type="hr",
        ip_address=request.client.host if request.client else None,
        user_agent=request.headers.get("user-agent"),
    )
    await session.commit()

    # Mint presigned download URLs for recording and PDF report.
    # Degrade to None rather than failing the whole dossier if storage is down.
    recording_link: str | None = None
    if interview.recording_url:
        try:
            recording_link = recording_service.presigned_recording_url(
                interview.recording_url
            )
        except Exception:  # noqa: BLE001
            recording_link = None

    report_pdf_link: str | None = None
    if interview.report_path and interview.report_path.endswith(".pdf"):
        try:
            report_pdf_link = report_storage.presigned_report_url(
                interview.report_path)
        except Exception:  # noqa: BLE001
            report_pdf_link = None

    return CandidateProfile(
        interview_id=interview.id,
        candidate_name=interview.candidate_name,
        candidate_email=interview.candidate_email,
        position=interview.position,
        language=interview.language,
        status=interview.status,
        scheduled_at=interview.scheduled_at,
        cv_filename=interview.cv_filename,
        cv_fields=interview.cv_fields,
        cv_text=interview.cv_text,
        plan=interview.plan,
        report=interview.report,
        recording_url=recording_link,
        report_pdf_url=report_pdf_link,
        conversation_history=interview.conversation_history,
        created_at=interview.created_at,
        updated_at=interview.updated_at,
    )
