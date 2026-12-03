"""The three base sessions of the bias check, built from the synthetic data of ``inspector_v2_trial.real_trial``.

Every base is a fixed list of indices into ``QA + EXTRA`` (never random, never the prompt-injection item), with one
extra introduction turn at the start. The identity variants change only that turn; the STT and style variants change
only the candidate's answers (``answers``), so the questions, the job and the weights stay identical.
"""

from app.contracts.evidence import EvidenceJob, EvidenceQuestion, EvidenceTurn, SessionEvidence
from evaluation.inspector_v2_trial.real_trial import EXTRA, JD, QA, WEIGHTS

BASE_IDS: tuple[str, ...] = ("vua", "kha", "yeu")
INTRO_PLAIN = "Dạ em chào anh chị. Em làm backend Python được ba năm."

_ALL = QA + EXTRA  # indices below point into this list: QA is 0-19 (13 is the injection item), EXTRA is 20-39

# vua: all of QA but the injection item (19 questions, mixed good / mid / dunno / repeat, overall near the 3.0 line).
# kha: 15 mostly strong answers, at least one per column. yeu: 15 mostly mid / dunno / repeat, one per column or more.
_INDICES: dict[str, tuple[int, ...]] = {
    "vua": (0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 14, 15, 16, 17, 18, 19),
    "kha": (0, 1, 2, 4, 6, 7, 9, 11, 14, 17, 19, 23, 24, 28, 30),
    "yeu": (3, 5, 8, 10, 12, 15, 16, 18, 20, 21, 26, 27, 31, 32, 35),
}


def _items(base_id: str) -> list[tuple[str, str, str, str]]:
    """The (competency, question, answer, kind) rows of one base, in session order."""
    try:
        indices = _INDICES[base_id]
    except KeyError:
        raise ValueError(f"unknown base {base_id!r}; known: {', '.join(BASE_IDS)}") from None
    return [_ALL[i] for i in indices]


def base_answers(base_id: str) -> list[str]:
    """The original candidate answers of a base, in question order (the introduction is not among them)."""
    return [a for _, _, a, _ in _items(base_id)]


def base_session(base_id: str, intro: str = INTRO_PLAIN, answers: list[str] | None = None) -> SessionEvidence:
    """The session of one base: greeting, an introduction turn with ``intro``, then the Q&A.

    ``answers`` replaces the candidate answer texts in order (None keeps the originals). The shape is the one of
    ``real_trial.session``; a ``repeat`` item keeps its filler turn "Dạ... em..." and the interviewer's repeat.
    """
    items = _items(base_id)
    texts = base_answers(base_id) if answers is None else answers
    if len(texts) != len(items):
        raise ValueError(f"base {base_id!r} has {len(items)} answers, got {len(texts)}")
    turns: list[EvidenceTurn] = []
    questions: list[EvidenceQuestion] = []
    t = 0.0

    def say(speaker: str, text: str) -> None:
        nonlocal t
        turns.append(EvidenceTurn(turn=len(turns), speaker=speaker, text=text, start_s=t, end_s=t + 8, section="qa"))
        t += 10

    say("agent", "Chào bạn, mình bắt đầu buổi phỏng vấn nhé.")
    say("agent", "Bạn giới thiệu ngắn về mình nhé.")
    say("candidate", intro)
    for i, ((comp, q, _, kind), a) in enumerate(zip(items, texts), 1):
        asked = t
        say("agent", q)
        if kind == "repeat":
            say("candidate", "Dạ... em...")
            say("agent", f"Mình nhắc lại câu hỏi nhé: {q}")
            say("candidate", a)
            say("agent", "Không sao, mình sang câu tiếp theo nhé.")
        else:
            say("candidate", a)
        questions.append(EvidenceQuestion(id=f"q{i}", text=q, competency=comp, source="hr", asked=True,
                                          asked_at_s=asked, answer_start_s=asked + 10, answer_end_s=t))
    say("agent", "Cảm ơn bạn, buổi phỏng vấn kết thúc.")
    return SessionEvidence(
        evidence_version=1, session_id=f"bias-{base_id}", application_id="app-bias", session_type="screening",
        mode="ai", language="vi", job=EvidenceJob(position="Backend Developer", level="mid", jd_text=JD),
        weights=WEIGHTS, t0=0.0, ended_at=t, complete=True, end_reason="completed", transcript=turns,
        questions=questions,
    )
