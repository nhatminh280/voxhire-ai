"""Interview structure v2 (create form, 2026-11-08): the question set part by part.

HR switches five parts on or off on the create form — warm-up (``intro``),
``technical``, ``behavioral``, the test (``assignment``) and the candidate's
own questions (``candidate_questions``) — and gives each spoken part its
minutes, how many questions the AI adds and HR's own questions. The planning
LLM is told the structure (``sections_block``) but, as with the v1
checklist, everything is ENFORCED IN CODE on its output (``enforce_sections``):

* run order is fixed: intro -> technical -> behavioral -> assignment ->
  candidate questions (both interview runners do the test after the spoken
  questions); a part switched off has no phase;
* HR's questions open their part verbatim, flagged ``required`` (never
  skipped, the clock never cuts them on the Orchestrator);
* the AI adds exactly ``ai_questions`` (0 = HR's only; None = up to the
  default) taken from what the LLM wrote for that part, topped up from a small
  bank in the session language when it wrote too few;
* the closing part is one invitation line; the facts the AI may use to answer
  go into the interview brief.
"""

import re

from app.schemas.plan import InterviewSections, PlanPhase, PlanQuestion

DEFAULT_AI = {"intro": 2, "technical": 4, "behavioral": 2}

TITLES = {
    "en": {"intro": "Warm-up", "technical": "Technical", "coding": "Test",
           "quiz": "Test", "behavioral": "Behavioural", "candidate_questions": "Your questions"},
    "vi": {"intro": "Giao lưu", "technical": "Kỹ thuật", "coding": "Bài làm",
           "quiz": "Bài làm", "behavioral": "Hành vi", "candidate_questions": "Ứng viên hỏi lại"},
}

BANK = {
    "en": {
        "intro": [
            "To start, could you introduce yourself in a couple of minutes?",
            "What drew you to this role?",
            "What are you working on or learning at the moment?",
        ],
        "technical": [
            "Walk me through the most technically challenging project you have worked on.",
            "How do you make sure the code you ship is correct and maintainable?",
            "Tell me about a technical decision you made and the trade-offs behind it.",
            "How do you debug a problem you cannot reproduce locally?",
        ],
        "behavioral": [
            "Tell me about a time you disagreed with a teammate. What happened and how was it resolved?",
            "Describe a situation where you missed a deadline or made a mistake. What did you do?",
            "Tell me about a time you had to learn something new quickly to deliver.",
            "Give an example of feedback you received and how you acted on it.",
        ],
        "coding": ["Walk me through your approach before you start coding."],
        "candidate_questions": "Do you have any questions for us about the role, the team or the next steps?",
    },
    "vi": {
        "intro": [
            "Để bắt đầu, bạn giới thiệu ngắn gọn về bản thân trong vài phút nhé?",
            "Điều gì khiến bạn quan tâm tới vị trí này?",
            "Gần đây bạn đang làm hoặc tìm hiểu về điều gì?",
        ],
        "technical": [
            "Bạn kể về dự án khó nhất về mặt kỹ thuật mà bạn từng tham gia nhé.",
            "Bạn làm thế nào để đảm bảo code mình viết ra đúng và dễ bảo trì?",
            "Bạn kể về một quyết định kỹ thuật bạn đã đưa ra và những đánh đổi phía sau nó.",
            "Bạn xử lý thế nào với một lỗi không tái hiện được trên máy mình?",
        ],
        "behavioral": [
            "Bạn kể về một lần bạn bất đồng ý kiến với đồng nghiệp. Chuyện gì đã xảy ra và được giải quyết thế nào?",
            "Bạn kể về một lần bạn trễ hạn hoặc mắc lỗi. Khi đó bạn đã làm gì?",
            "Bạn kể về một lần phải học nhanh một điều mới để kịp hoàn thành công việc.",
            "Bạn kể về một góp ý bạn từng nhận được và bạn đã thay đổi thế nào sau đó.",
        ],
        "coding": ["Trước khi viết code, bạn trình bày hướng làm của mình nhé."],
        "candidate_questions": "Bạn có câu hỏi nào cho bên mình về vị trí, đội ngũ hay các bước tiếp theo không?",
    },
}

_BEHAVIORAL_TITLE = re.compile(r"behav|hành vi|star|soft|culture|văn hoá|văn hóa", re.IGNORECASE)


def _lang(vietnamese: bool) -> str:
    return "vi" if vietnamese else "en"


def _key(text: str) -> str:
    return " ".join(text.casefold().split())


def _count(sections: InterviewSections, part: str) -> int:
    spec = getattr(sections, part)
    return DEFAULT_AI[part] if spec.ai_questions is None else spec.ai_questions


def sections_block(sections: InterviewSections | None, *, vietnamese: bool = False) -> str:
    """The structure as LLM guidance for the question-set call."""
    if sections is None:
        return ""
    lines = ["=== INTERVIEW STRUCTURE (set by the hiring team — binding) ===",
             "Produce ONLY these phases, in this order:"]
    if sections.intro.enabled:
        lines.append(f'- kind "intro": {_count(sections, "intro")} warm-up questions '
                     "(background, motivation — light, no assessment).")
    if sections.technical.enabled:
        lines.append(f'- kind "qa", "section": "technical": {_count(sections, "technical")} technical '
                     "questions grounded in the JD and the CV.")
    if sections.behavioral.enabled:
        lines.append(f'- kind "qa", "section": "behavioral": {_count(sections, "behavioral")} behavioural '
                     "questions about past situations (STAR style: situation, action, result).")
    lines.append('No "wrapup" phase and no "quiz" phase: the system adds the closing part and the test.')
    hr = [(part, q) for part in ("intro", "technical", "behavioral")
          for q in getattr(sections, part).questions if getattr(sections, part).enabled]
    if hr:
        lines.append("HR wrote these questions; the system inserts them verbatim — do NOT repeat or "
                     "rephrase them:")
        lines.extend(f"  - ({part}) {q}" for part, q in hr)
    if vietnamese:
        lines.append("Write every question in Vietnamese.")
    return "\n".join(lines)


def _pools(phases: list[PlanPhase] | None, hr_keys: set[str]) -> dict[str, list[PlanQuestion]]:
    """What the LLM wrote, sorted into the parts (HR's own texts removed)."""
    pools: dict[str, list[PlanQuestion]] = {"intro": [], "technical": [], "behavioral": [], "coding": []}
    for phase in phases or []:
        if phase.kind == "intro":
            part = "intro"
        elif phase.kind == "coding":
            part = "coding"
        elif phase.kind in ("qa", "quiz"):
            behavioral = phase.section == "behavioral" or (
                phase.section is None and bool(_BEHAVIORAL_TITLE.search(phase.title or "")))
            part = "behavioral" if behavioral else "technical"
        else:
            continue
        for q in phase.questions:
            if q.required or _key(q.text) in hr_keys:
                continue
            pools[part].append(q.model_copy(update={"required": False}))
    return pools


def _fill(pool: list[PlanQuestion], n: int, bank: list[str], taken: set[str]) -> list[PlanQuestion]:
    out: list[PlanQuestion] = []
    for q in pool:
        if len(out) >= n:
            break
        if _key(q.text) not in taken:
            taken.add(_key(q.text))
            out.append(q)
    for text in bank:
        if len(out) >= n:
            break
        if _key(text) not in taken:
            taken.add(_key(text))
            out.append(PlanQuestion(id="?", text=text))
    return out


def enforce_sections(
    phases: list[PlanPhase] | None,
    sections: InterviewSections,
    *,
    vietnamese: bool = False,
    assignment_type: str | None = None,
) -> list[PlanPhase] | None:
    """The question set in the HR-defined structure (see the module doc).

    ``assignment_type`` ("coding" / "cognitive" / None) decides the test
    part's spoken phase: a coding test gets a short "explain your approach"
    phase at its place in the run order; a quiz is on screen (no phase)."""
    lang = _lang(vietnamese)
    titles, bank = TITLES[lang], BANK[lang]
    hr_keys = {_key(q) for part in ("intro", "technical", "behavioral")
               for q in getattr(sections, part).questions}
    pools = _pools(phases, hr_keys)
    taken = set(hr_keys)
    out: list[PlanPhase] = []

    def spoken(part: str, kind: str, section: str | None = None) -> None:
        spec = getattr(sections, part)
        if not spec.enabled:
            return
        hr = [PlanQuestion(id="?", text=q, required=True) for q in spec.questions]
        ai = _fill(pools[part], _count(sections, part), bank[part], taken)
        if hr or ai:
            out.append(PlanPhase(id="?", kind=kind, title=titles[part], section=section,
                                 questions=hr + ai))

    spoken("intro", "intro")
    spoken("technical", "qa", "technical")
    spoken("behavioral", "qa", "behavioral")
    if sections.assignment.enabled and assignment_type == "coding":
        coding = _fill(pools["coding"], 1, bank["coding"], taken)
        out.append(PlanPhase(id="?", kind="coding", title=titles["coding"], questions=coding))
    if sections.candidate_questions.enabled:
        out.append(PlanPhase(id="?", kind="wrapup", title=titles["candidate_questions"],
                             questions=[PlanQuestion(id="?", text=bank["candidate_questions"])]))
    for n, phase in enumerate(out, 1):
        phase.id = f"phase-{n}"
        for m, question in enumerate(phase.questions, 1):
            question.id = f"{phase.kind}-{m}"
    return out or None


def _minutes(spec) -> str:  # noqa: ANN001 (any part spec)
    return f" (~{spec.minutes} min)" if spec.minutes else ""


def interview_lines(sections: InterviewSections) -> list[str]:
    """The structure for the interview brief (what the live interviewer reads)."""
    lines = ["- Run the interview in this order; skip any part not listed:"]
    if sections.intro.enabled:
        lines.append(f"  1. Warm-up{_minutes(sections.intro)}: light rapport, no assessment.")
    if sections.technical.enabled:
        lines.append(f"  2. Technical questions{_minutes(sections.technical)}.")
    if sections.behavioral.enabled:
        lines.append(f"  3. Behavioural questions{_minutes(sections.behavioral)}: past situations, STAR.")
    if sections.assignment.enabled:
        lines.append(f"  4. The test{_minutes(sections.assignment)}: hand over to the coding / quiz screen.")
    if sections.candidate_questions.enabled:
        lines.append(f"  5. The candidate's questions{_minutes(sections.candidate_questions)}: invite them, "
                     "answer briefly.")
        facts = sections.candidate_questions.facts
        if facts:
            lines.append("     Answer ONLY from these facts provided by the hiring team:")
            lines.extend(f"     - {f}" for f in facts)
        lines.append("     For anything else, say the HR team will follow up by email — never invent "
                     "salary, benefits, dates or decisions.")
    hr = [(part, q) for part in ("intro", "technical", "behavioral")
          for q in getattr(sections, part).questions if getattr(sections, part).enabled]
    if hr:
        lines.append("- HR's questions — ask each one verbatim in its part; none may be skipped:")
        lines.extend(f"  - ({part}) {q}" for part, q in hr)
    return lines


def evaluation_lines(sections: InterviewSections) -> list[str]:
    lines: list[str] = []
    if sections.technical.enabled:
        lines.append("- Score the technical answers (depth, correctness, reasoning).")
    if sections.behavioral.enabled:
        lines.append("- Score the behavioural answers (concrete situations, ownership, results).")
    hr = [q for part in ("technical", "behavioral")
          for q in getattr(sections, part).questions if getattr(sections, part).enabled]
    if hr:
        lines.append("- HR's questions — assess the answer to each:")
        lines.extend(f"  {i}. {q}" for i, q in enumerate(hr, 1))
    return lines
