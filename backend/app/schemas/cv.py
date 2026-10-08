from pydantic import BaseModel, Field


class CVFields(BaseModel):
    name: str | None = Field(default=None, description="Candidate full name")
    email: str | None = Field(default=None, description="Detected email address")
    phone: str | None = Field(default=None, description="Detected phone number")
    summary: str | None = Field(default=None, description="Profile / objective text")
    skills: list[str] = Field(default_factory=list, description="Extracted skills")
    experience: list[str] = Field(
        default_factory=list, description="Work-experience lines / entries"
    )
    education: list[str] = Field(
        default_factory=list, description="Education entries"
    )
    raw_text: str = Field(default="", description="Full extracted plain text")
