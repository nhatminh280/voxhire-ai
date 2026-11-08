"""I/O of the HR live-question helpers (``/api/v1/hr-assist``)."""

from pydantic import BaseModel, Field, field_validator


def session_language(value: object) -> str:
    """The session language is exactly ``en`` or ``vi`` (HR's create-form choice)."""
    return "vi" if str(value or "").strip().lower().startswith("vi") else "en"


class TranscribeResponse(BaseModel):
    text: str
    language: str


class PolishRequest(BaseModel):
    language: str = "en"
    text: str = Field(..., min_length=1, max_length=1000)
    phase_kind: str = Field(default="qa", max_length=20)
    existing: list[str] = Field(default_factory=list, max_length=80)

    @field_validator("language", mode="before")
    @classmethod
    def _two_languages(cls, value: object) -> str:
        return session_language(value)


class PolishResponse(BaseModel):
    original: str
    question: str
    language: str
    # 1-based index into ``existing`` of a question asking the same thing
    duplicate_of: int | None = None
    # False: the LLM was unavailable and ``question`` is the HR's own text
    polished: bool = True
