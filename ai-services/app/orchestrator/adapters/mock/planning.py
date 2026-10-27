"""Mock Planning Agent: keyword grounding and fixed column weights (no LLM)."""

from __future__ import annotations

import re
from collections import Counter

from app.contracts import Competency, InterviewRequest, JdSkill, PlanContract, ScoreColumn, SkillKind

# skill keyword → IT area (I1: software and AI first, sometimes infra)
KNOWN_SKILLS: dict[str, str] = {
    "python": "backend", "java": "backend", "sql": "backend", "postgresql": "backend",
    "fastapi": "backend", "docker": "infra", "kubernetes": "infra", "linux": "infra",
    "react": "frontend", "javascript": "frontend", "typescript": "frontend",
    "pytorch": "ai", "pandas": "ai", "llm": "ai", "rag": "ai",
}
_WEIGHTS = [
    (ScoreColumn.technical_depth, 35), (ScoreColumn.problem_solving, 25),
    (ScoreColumn.domain_knowledge, 20), (ScoreColumn.communication, 20),
]


def _mentions(text: str, skill: str) -> bool:
    return re.search(rf"\b{re.escape(skill)}\b", text.lower()) is not None


class MockPlanning:
    def plan(self, request: InterviewRequest) -> PlanContract:
        found = [s for s in KNOWN_SKILLS if _mentions(request.jd, s)] or ["programming"]
        areas = Counter(KNOWN_SKILLS.get(s, "backend") for s in found)
        skills = [
            JdSkill(
                name=s,
                column=ScoreColumn.technical_depth,
                # I2b: the CV claims it → verify it; the CV is silent → JD gap
                kind=SkillKind.verify_cv if _mentions(request.cv, s) else SkillKind.jd_gap,
            )
            for s in found
        ]
        return PlanContract(
            seniority_level=request.level,
            seniority_reason="HR chọn cấp khi tạo buổi",
            domain=areas.most_common(1)[0][0],
            competencies=[Competency(name=c, weight=w) for c, w in _WEIGHTS],
            jd_skills=skills,
            source="mock-planning",
        )
