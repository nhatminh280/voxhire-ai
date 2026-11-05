"""Mock Inspector: fixed-rule scoring of the content only (#12).

It receives ``InspectorInput``, which has no proctoring field, so cheating data
cannot reach the score.
"""

from __future__ import annotations

from app.contracts import (
    CodingEval,
    CompetencyScore,
    EvaluationContract,
    InspectorInput,
    Recommendation,
    ScoreCard,
    ScoreColumn,
    SkillFinding,
    Track,
)


class MockInspector:
    def evaluate(self, inp: InspectorInput) -> EvaluationContract:
        answers = [t for t in inp.transcript.turns if t.role == "candidate" and len(t.content.split()) >= 3]
        quiz = inp.quiz_result
        quiz_ratio = quiz.correct / quiz.total if quiz else 0.0
        total_w = sum(c.weight for c in inp.plan.competencies) or 1
        comps: list[CompetencyScore] = []
        for i, col in enumerate(inp.plan.competencies):
            quote = " ".join(answers[i % len(answers)].content.split()[:6]) if answers else None
            if quote is None:
                score = 0.0  # 0 = no evidence (rubric §2)
            elif col.name == ScoreColumn.technical_depth:
                score = round(2 + 3 * quiz_ratio, 1)
            else:
                score = 3.0
            comps.append(CompetencyScore(name=col.name.value, score=score, weight=col.weight / total_w,
                                         evidence=quote, rationale="mock: luật cố định"))
        overall = round(sum(c.score * c.weight for c in comps), 2)
        if overall >= 3.5:
            rec = Recommendation.hire
        elif overall >= 2.5:
            rec = Recommendation.lean_hire
        else:
            rec = Recommendation.no_hire
        runs = [p.last_run for p in inp.problem_results if p.last_run is not None]
        passed, total = sum(r.passed for r in runs), sum(r.total for r in runs)
        coding = CodingEval(
            correctness=round(5 * passed / total, 1) if total else 0.0, code_quality=3.0,
            problem_solving=3.0, communication=3.0, tests_passed=passed, tests_total=total,
        ) if inp.problem_results else None
        findings = [SkillFinding(skill=s.name, column=s.column, evidence=_first_mention(inp, s.name))
                    for s in inp.plan.jd_skills]
        card = ScoreCard(
            candidate_name=inp.candidate_name, position=inp.position, track=Track.tech,
            overall_score=overall, recommendation=rec, headline="Mock Inspector",
            competencies=comps, coding_eval=coding, skill_findings=findings,
        )
        return EvaluationContract(interview_id=inp.interview_id, scorecard=card, source="mock-inspector")


def _first_mention(inp: InspectorInput, skill: str) -> str | None:
    for t in inp.transcript.turns:
        if t.role == "candidate" and skill.lower() in t.content.lower():
            return t.content[:160]
    return None
