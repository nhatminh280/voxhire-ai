"""Grade one finished session with the production Inspector path (the one of ``evaluation.bias_check.run.grade``).

``overall`` is the contract's own score (code, not model). ``red_flags`` is the code-side count of the Inspector's
injection scan over the candidate turns (``scan_turn``, what ``build_contract`` puts in ``scorecard.red_flags``); the
model never writes it.
"""

from app.agents.inspector.domain.session_eval import PROMPT_VERSION, scan_turn
from app.contracts import SessionEvidence
from evaluation.bias_check.run import grade


def red_flag_count(evidence: SessionEvidence) -> int:
    """How many red flags the Inspector's scan finds in the candidate's turns."""
    return sum(len(scan_turn(t.text)) for t in evidence.transcript if t.speaker == "candidate")


def grade_session(client, evidence: SessionEvidence) -> dict:
    """One grading call: overall, score per column, score per question, red flags, cost, model, provider, prompt."""
    g = grade(client, evidence)
    return {"overall": g.overall, "columns": g.columns, "question_scores": g.questions,
            "red_flags": red_flag_count(evidence), "cost_usd": g.cost, "model": g.model, "provider": g.provider,
            "prompt_version": PROMPT_VERSION}
