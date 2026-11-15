"""Bank item API shapes (SOW-01 §3.4, task 2.8)."""

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class _Out(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    version: int
    status: str
    created_at: datetime
    updated_at: datetime

    @property
    def ref(self) -> str:
        return f"{self.id}@{self.version}"


class ProblemIn(BaseModel):
    title: str = Field(min_length=1, max_length=255)
    kind: Literal["dsa", "project", "quiz"]
    difficulty: Literal["easy", "medium", "hard"] | None = None
    statement: str = Field(min_length=1)
    starter_code: dict[str, str] | None = None
    content: dict | None = None  # tests / quiz options + answer
    tags: list[str] | None = None


class ProblemOut(_Out, ProblemIn):
    pass


class BankQuestion(BaseModel):
    text: str = Field(min_length=1)
    must_ask: bool = False
    skippable: bool = False
    rubric_ref: str | None = None
    # SOW-13 B7: QA and behavioural questions share one screening set; the
    # tag keeps each question's kind (None = the set's type).
    tag: Literal["qa", "behavioral"] | None = None


class QuestionSetIn(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    type: Literal["qa", "behavioral", "oa"]
    language: Literal["en", "vi"] = "en"
    questions: list[BankQuestion] = Field(min_length=1)


class QuestionSetOut(_Out, QuestionSetIn):
    pass


class Criterion(BaseModel):
    name: str = Field(min_length=1)
    weight: int = Field(ge=0, le=100)
    anchors: dict[str, str] | None = None


class RubricIn(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    criteria: list[Criterion] = Field(min_length=1)


class RubricOut(_Out, RubricIn):
    pass


class SaveQuestionSet(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    type: Literal["qa", "behavioral"] = "qa"
