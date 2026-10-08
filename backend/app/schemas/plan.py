from pydantic import BaseModel, Field


class TestCase(BaseModel):
    label: str
    inputs: list
    expected: object


class InterviewPlan(BaseModel):
    """Planning Agent output — 3 "golden brief" markdown.

    Mirror của ai-services `InterviewPlan`. Backend lưu nguyên vào
    ``interviews.plan`` (JSONB) rồi phân phối cho từng agent hạ nguồn theo
    interview_id (Interview Agent đọc ``interview_brief``, Inspector đọc
    ``evaluation_brief``, Code Assignment đọc ``assignment_brief``).

    ``assignment_brief`` là brief CHUNG cho bài tập: nó mang directive (tiếng Anh)
    gợi ý loại bài (coding hay cognitive test) + bật/tắt AI assistant, nhưng artifact
    cụ thể (đề code hoặc bộ câu hỏi) chỉ được Assignment Agent sinh khi ứng viên
    vào buổi phỏng vấn.
    """

    interview_brief: str
    evaluation_brief: str
    assignment_brief: str
    duration_minutes: int = Field(default=45, ge=5)
    source: str = Field(
        default="planning-agent",
        description="Origin of the plan: 'planning-agent' or 'mock'",
    )


class PlanRequest(BaseModel):
    """Payload the backend sends to the planning agent (ai-services).

    Phải khớp 1-1 với ai-services `PlanRequest`: agent LLM đọc thẳng CV ở dạng
    markdown/text thô (`cv_markdown`), không nhận structured fields.
    """

    jd_text: str
    cv_markdown: str
    position: str | None = None
    special_requirements: str | None = None
