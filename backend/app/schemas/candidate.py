from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from app.common.enums import InterviewStatus


class CandidateProfile(BaseModel):
    """HR-facing candidate dossier, keyed by interview id.

    In the current data model one interview == one candidate, so the
    candidate id is the interview id. Bundles everything HR reviews on the
    candidate page: CV, evaluation report, recording link, and session info.
    """

    model_config = ConfigDict(from_attributes=True)

    interview_id: UUID
    candidate_name: str | None
    candidate_email: str | None
    position: str | None
    language: str
    status: InterviewStatus
    scheduled_at: datetime | None

    cv_filename: str | None
    cv_fields: dict | None
    cv_text: str | None

    plan: dict | None
    report: dict | None
    recording_url: str | None
    report_pdf_url: str | None
    conversation_history: list | None

    created_at: datetime
    updated_at: datetime
