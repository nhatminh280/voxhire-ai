"""I/O of the human-led call routes (SOW-13 §5.4): the shared notepad, the
interviewer's notes and the interviewer's bank problem picker."""

from typing import Literal

from pydantic import BaseModel, Field, field_validator

# The notepad and the notes are plain text; 100 KB each is far more than a
# live session produces, and keeps one PUT (every few seconds) cheap.
TEXT_MAX_BYTES = 100 * 1024


def check_text_size(value: str) -> str:
    """Refuse a text longer than ``TEXT_MAX_BYTES`` (UTF-8 bytes)."""
    if len(value.encode("utf-8")) > TEXT_MAX_BYTES:
        raise ValueError(f"at most {TEXT_MAX_BYTES // 1024} KB of text")
    return value


class NotepadProblem(BaseModel):
    """The bank problem the interviewer shows the candidate (``ui:problem``)."""

    id: str = Field(min_length=1, max_length=128)  # "<uuid>@<version>"
    title: str = Field(default="", max_length=255)
    statement: str = Field(default="", max_length=50_000)


class NotepadIn(BaseModel):
    """``PUT /sessions/{sid}/notepad`` — the interviewer's autosave."""

    text: str = ""
    mode: Literal["qa", "coding"] = "qa"
    problem: NotepadProblem | None = None

    @field_validator("text")
    @classmethod
    def _text_fits(cls, value: str) -> str:
        return check_text_size(value)


class NotepadOut(BaseModel):
    """``interview_sessions.notepad`` as the call pages read it back."""

    text: str = ""
    mode: Literal["qa", "coding"] = "qa"
    problem: NotepadProblem | None = None
    # Epoch seconds on the server clock; None until the first save.
    updated_at: float | None = None


class NotesIn(BaseModel):
    """``PUT /sessions/{sid}/notes`` — the interviewer's notes."""

    text: str = ""

    @field_validator("text")
    @classmethod
    def _text_fits(cls, value: str) -> str:
        return check_text_size(value)


class NotesOut(BaseModel):
    text: str = ""


class BankProblemOut(BaseModel):
    """One approved coding problem for the interviewer's picker (no tests)."""

    id: str  # "<uuid>@<version>"
    title: str
    statement: str
    starter_code: str = ""
    difficulty: str | None = None
