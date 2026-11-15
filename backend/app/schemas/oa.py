"""Request bodies of the OA test routes (SOW-13 §5.2).

Responses are plain dicts built by ``services/oa_service.view`` per audience:
a candidate view never carries an answer key or a hidden test.
"""

from typing import Annotated

from pydantic import BaseModel, Field

MAX_CODE_CHARS = 100_000
Code = Annotated[str, Field(max_length=MAX_CODE_CHARS)]


class OaAnswersIn(BaseModel):
    """Quiz answers to merge: ``{item_id: option_index}`` (null clears one)."""

    answers: dict[str, int | None] = Field(default_factory=dict)


class OaCodeIn(BaseModel):
    """One coding task's current source (autosave, or the code to run)."""

    task_id: str = Field(min_length=1, max_length=128)
    code: Code


class OaSubmitIn(BaseModel):
    """Optional last unsaved edits sent with the submit; ``auto`` = the
    candidate's timer ran out (the page submitted on its own)."""

    answers: dict[str, int | None] | None = None
    code: dict[str, Code] | None = None
    auto: bool = False
