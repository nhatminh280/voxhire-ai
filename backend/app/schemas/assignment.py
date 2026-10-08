from enum import Enum
from typing import Literal

from pydantic import BaseModel, Field

from app.schemas.plan import TestCase


class AssignmentType(str, Enum):
    coding = "coding"
    cognitive = "cognitive"


class CodingMode(str, Enum):
    dsa = "dsa"
    project = "project"


class MCQQuestion(BaseModel):
    prompt: str
    options: list[str] = Field(min_length=4, max_length=4)
    answer: str
    explanation: str | None = None


class CodingChallenge(BaseModel):
    mode: CodingMode
    title: str
    difficulty: str = Field(default="medium")
    statement: str
    function_name: str = Field(default="solution")
    starter_code: str = Field(default="def solution():\n    pass\n")
    test_cases: list[TestCase] = Field(default_factory=list)
    ai_assistant_enabled: bool = False
    allowed_resources: list[str] = Field(default_factory=list)


class CognitiveTest(BaseModel):
    topic: str
    questions: list[MCQQuestion] = Field(default_factory=list)


class Assignment(BaseModel):
    """Mirror of ai-services Assignment. Standalone copy — the backend does not
    import from ai-services. Keep in sync with ai-services/app/schemas/assignment.py."""

    type: AssignmentType
    summary: str
    coding: CodingChallenge | None = None
    cognitive: CognitiveTest | None = None
    source: str = "assignment-agent"


class GenerateAssignmentRequest(BaseModel):
    """Optional overrides when (re)generating an assignment for an interview."""

    track: Literal["tech", "nontech"] | None = None
    coding_mode: Literal["dsa", "project"] | None = None
    level: str | None = None


class CodingAssistantRequest(BaseModel):
    enabled: bool


class SubmitAssignmentRequest(BaseModel):
    type: Literal["coding", "cognitive", "sandbox"]
    # Cognitive: chosen option letters, one per question (e.g. ["A", "C", ...]).
    answers: list[str] | None = None
    # Coding: the submitted source and its language.
    code: str | None = None
    language: str = "python"
    # Sandbox (project) mode: the submitted files keyed by path.
    files: dict[str, str] | None = None
