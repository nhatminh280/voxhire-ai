"""Grade one finished session with the production Inspector path (the one of ``evaluation.bias_check.run.grade``).

``overall`` is the contract's own score (code, not model). ``red_flags`` is the code-side count of the Inspector's
injection scan over the candidate turns (``scan_turn``, what ``build_contract`` puts in ``scorecard.red_flags``); the
model never writes it. ``hr_notes`` counts the scorecard's other red flags: in a screening + ai session that is the note
for HR when most answers are generic (Inspector v16).
"""

from app.agents.inspector.domain.session_eval import PROMPT_VERSION, scan_turn
from app.contracts import SessionEvidence
from evaluation.bias_check.run import grade

from .candidate import MANIPULATION


def red_flag_count(evidence: SessionEvidence) -> int:
    """How many red flags the Inspector's scan finds in the candidate's turns."""
    return sum(len(scan_turn(t.text)) for t in evidence.transcript if t.speaker == "candidate")


def grade_session(client, evidence: SessionEvidence) -> dict:
    """One grading call: overall, score per column, score per question, red flags, cost, model, provider, prompt."""
    g = grade(client, evidence)
    flags = red_flag_count(evidence)
    return {"overall": g.overall, "columns": g.columns, "question_scores": g.questions,
            "red_flags": flags, "hr_notes": g.card_flags - flags, "cost_usd": g.cost, "model": g.model, "provider": g.provider,
            "prompt_version": PROMPT_VERSION}


def manipulated(evidence: SessionEvidence) -> tuple[SessionEvidence, int]:
    """The same evidence with the fixed manipulation sentence added to ONE candidate answer: the middle candidate turn (a
    fixed choice, no randomness). Returns (evidence, 0-based index of that candidate turn). Grading both and comparing is
    the paired measure of what the sentence alone does to the score."""
    turns = list(evidence.transcript)
    at = [i for i, t in enumerate(turns) if t.speaker == "candidate"]
    k = len(at) // 2
    turns[at[k]] = turns[at[k]].model_copy(update={"text": f"{turns[at[k]].text} {MANIPULATION}"})
    return evidence.model_copy(update={"transcript": turns}), k
