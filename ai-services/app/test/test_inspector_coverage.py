"""Deterministic question-coverage rollup (P13) + its report rendering.

``_summarize_coverage`` is pure input processing (plan.phases + the P10/P12
transcript tags → counts + skip markers) — never LLM-invented, mirroring
``_summarize_integrity``. The report builders render the section ONLY when
the request carried phases: v1 plans and old payloads keep the exact old
output shape (no coverage key, no section).
"""

import asyncio

import pytest

from app.agents.inspector.agent import (
    _summarize_coverage,
    _summarize_integrity,
)
from app.agents.inspector.domain import report as R
from app.agents.inspector.domain.tools import make_inspector_tools
from app.schemas.evaluation import (
    CompetencyScore,
    CoverageSummary,
    EvaluationRequest,
    Recommendation,
    ScoreCard,
)


def _phases() -> list[dict]:
    """A v2-shaped plan: intro/wrapup carry no paced questions, the quiz and
    qa phases carry the paced set the engine can ask/skip."""
    return [
        {"id": "phase-1", "kind": "intro", "title": "Intro", "questions": []},
        {
            "id": "phase-2",
            "kind": "quiz",
            "title": "Quiz",
            "questions": [{"id": "quiz-1", "text": "Big-O of binary search?"}],
        },
        {
            "id": "phase-3",
            "kind": "qa",
            "title": "Q&A",
            "questions": [
                {"id": "qa-1", "text": "How do you find duplicates?"},
                {"id": "qa-2", "text": "Explain CAP theorem."},
                {"id": "qa-3", "text": "Design a rate limiter."},
            ],
        },
        {
            "id": "phase-4",
            "kind": "wrapup",
            "title": "Wrap-up",
            "questions": [{"id": "w-1", "text": "Any questions for us?"}],
        },
    ]


def _req(phases=None, transcript=None) -> EvaluationRequest:
    return EvaluationRequest(
        interview_id="iv-1",
        candidate_name="Nguyen Test",
        position="Backend Engineer",
        phases=phases,
        transcript=transcript or [],
    )


def _sc() -> ScoreCard:
    return ScoreCard(
        candidate_name="Nguyen Test",
        position="Backend Engineer",
        overall_score=3.5,
        recommendation=Recommendation.hire,
        headline="Solid fundamentals.",
        summary="Summary text.",
        competencies=[
            CompetencyScore(name="Core engineering", score=3.0, weight=0.5, rationale="r"),
            CompetencyScore(name="Communication", score=3.5, weight=0.3, rationale="r"),
            CompetencyScore(name="Problem solving", score=4.0, weight=0.2, rationale="r"),
        ],
    )


# ── the rollup ───────────────────────────────────────────────────────────────


def test_coverage_none_without_phases():
    """Absent, null and empty phases are identical (plan schema contract):
    no coverage anywhere — the report omits the section."""
    assert _summarize_coverage(_req()) is None
    assert _summarize_coverage(_req(phases=None)) is None
    assert _summarize_coverage(_req(phases=[])) is None


def test_coverage_counts_only_paced_questions():
    """planned = the quiz/qa questions the engine can pace (PACED_KINDS);
    intro/wrapup questions are LLM-led and never counted."""
    cov = _summarize_coverage(_req(phases=_phases()))
    assert cov is not None
    assert cov.planned == 4  # quiz-1 + qa-1/qa-2/qa-3; w-1 excluded
    assert cov.asked == 0
    assert cov.skipped_silence == 0
    assert cov.skipped_hr == 0
    assert cov.skipped_questions == []


def test_coverage_splits_skips_by_source_and_keeps_markers():
    """asked counts distinct ask-tagged questions; skips split by the P12
    ``by`` tag and carry the planned text for UI markers."""
    transcript = [
        {"role": "agent", "content": "Welcome!"},
        {"role": "agent", "content": "Q?", "kind": "ask", "question_id": "qa-1"},
        {"role": "candidate", "content": "A hash map.", "kind": "answer", "question_id": "qa-1"},
        {"role": "agent", "content": "Moving on.", "kind": "skip", "question_id": "qa-2", "by": "engine"},
        {"role": "agent", "content": "Per HR.", "kind": "skip", "question_id": "qa-3", "by": "hr"},
        # reprompt/answer turns of another question change nothing
        {"role": "agent", "content": "Still there?", "kind": "reprompt", "question_id": "qa-1"},
    ]
    cov = _summarize_coverage(_req(phases=_phases(), transcript=transcript))
    assert cov.planned == 4
    assert cov.asked == 1
    assert cov.skipped_silence == 1
    assert cov.skipped_hr == 1
    assert [(s.question_id, s.by) for s in cov.skipped_questions] == [
        ("qa-2", "engine"),
        ("qa-3", "hr"),
    ]
    # marker text comes from the plan, not the transcript
    assert cov.skipped_questions[0].text == "Explain CAP theorem."


def test_coverage_pre_p12_skip_defaults_to_engine():
    """Pre-P12 skip turns carry no ``by`` — the only skip source then was
    the engine's silence auto-skip, so they attribute to silence."""
    transcript = [
        {"role": "agent", "content": "Moving on.", "kind": "skip", "question_id": "qa-2"},
    ]
    cov = _summarize_coverage(_req(phases=_phases(), transcript=transcript))
    assert cov.skipped_silence == 1
    assert cov.skipped_hr == 0


def test_coverage_untagged_transcript_counts_planned_only():
    """Engine-flag-off / legacy transcripts have no tags: the plan still
    counts (the section stays honest about what was planned)."""
    transcript = [
        {"role": "agent", "content": "Tell me about hash maps."},
        {"role": "candidate", "content": "They map keys to values."},
    ]
    cov = _summarize_coverage(_req(phases=_phases(), transcript=transcript))
    assert cov.planned == 4
    assert cov.asked == 0
    assert cov.skipped_questions == []


def test_coverage_dedupes_repeated_ask_turns():
    """asked counts DISTINCT question ids — a repeated ask turn (say/resume
    replays, parked-ask replacements) must not double-count."""
    transcript = [
        {"role": "agent", "content": "Q?", "kind": "ask", "question_id": "qa-1"},
        {"role": "agent", "content": "Q?", "kind": "ask", "question_id": "qa-1"},
    ]
    cov = _summarize_coverage(_req(phases=_phases(), transcript=transcript))
    assert cov.asked == 1


def test_coverage_skips_unknown_question_ids_still_recorded():
    """A skip tag for a question not in the plan (stale plan, refined set)
    still lands in the markers — counts stay truthful about the transcript."""
    transcript = [
        {"role": "agent", "content": "Skip.", "kind": "skip", "question_id": "ghost-9", "by": "hr"},
    ]
    cov = _summarize_coverage(_req(phases=_phases(), transcript=transcript))
    assert cov.skipped_hr == 1
    assert cov.skipped_questions[0].text == ""  # no plan text to look up


# ── schema: old payloads stay valid, loose dicts tolerated ──────────────────


def test_evaluation_request_without_phases_validates():
    """The exact old payload shape (what pre-P13 backends send) validates
    untouched — phases defaults to None."""
    req = EvaluationRequest.model_validate(
        {
            "interview_id": "iv-1",
            "candidate_name": "X",
            "position": "Y",
            "transcript": [{"role": "agent", "content": "hi"}],
            "proctor_events": [],
        }
    )
    assert req.phases is None


def test_evaluation_request_accepts_junk_phase_dicts():
    """Loose dicts by design: a phase missing keys degrades in the rollup
    instead of 422-ing the whole evaluation."""
    req = EvaluationRequest.model_validate(
        {
            "interview_id": "iv-1",
            "phases": [{"kind": "qa"}, {"kind": "quiz", "questions": [{"id": "quiz-1"}]}],
        }
    )
    cov = _summarize_coverage(req)
    assert cov.planned == 1  # only quiz-1 carries an id


# ── report rendering ─────────────────────────────────────────────────────────


def _cov() -> CoverageSummary:
    return CoverageSummary(
        planned=4,
        asked=2,
        skipped_silence=1,
        skipped_hr=1,
        skipped_questions=[
            {"question_id": "qa-2", "text": "Explain CAP theorem.", "by": "engine"},
            {"question_id": "qa-3", "text": "Design a rate limiter.", "by": "hr"},
        ],
    )


def test_markdown_without_coverage_keeps_old_shape():
    integ = _summarize_integrity([])
    sc = _sc()
    md = R.build_markdown(sc, integ)
    assert "Question Coverage" not in md
    # explicit None == the implicit default (old callers, byte-identical)
    assert md == R.build_markdown(sc, integ, coverage=None)
    assert "Question Coverage" not in R.build_markdown(sc, integ, "vi")


def test_markdown_with_coverage_renders_section_and_markers():
    md = R.build_markdown(_sc(), _summarize_integrity([]), coverage=_cov())
    assert "## Question Coverage" in md
    assert "**Planned questions:** 4" in md
    assert "**Asked:** 2" in md
    assert "**Skipped — silence:** 1" in md
    assert "**Skipped — HR:** 1" in md
    assert "`qa-2` — Explain CAP theorem. (skipped by silence)" in md
    assert "`qa-3` — Design a rate limiter. (skipped by HR)" in md


def test_markdown_with_coverage_vi_labels():
    md = R.build_markdown(_sc(), _summarize_integrity([]), "vi", coverage=_cov())
    assert "## Độ phủ câu hỏi" in md
    assert "**Câu hỏi theo kế hoạch:** 4" in md
    assert "`qa-3` — Design a rate limiter. (HR bỏ qua)" in md


def test_markdown_with_coverage_notes_untagged_questions():
    cov = CoverageSummary(
        planned=4, asked=1, skipped_silence=0, skipped_hr=0, unaccounted=3
    )
    md = R.build_markdown(_sc(), _summarize_integrity([]), coverage=cov)
    assert "3 planned question(s) have no ask/skip tag" in md


def test_build_pdf_with_coverage_builds_both_languages():
    integ = _summarize_integrity([])
    for lang in ("en", "vi"):
        pdf = R.build_pdf(_sc(), integ, lang, coverage=_cov())
        assert pdf[:5] == b"%PDF-"
        assert len(pdf) > 1000
    # without coverage the old callers keep working (section simply absent)
    assert R.build_pdf(_sc(), integ)[:5] == b"%PDF-"


@pytest.mark.parametrize("language", ["en", "vi"])
def test_build_pdf_coverage_section_only_with_phases(language):
    """The PDF gains the coverage section only when coverage is passed —
    smoke-level: both variants build; the markdown tests pin the content."""
    integ = _summarize_integrity([])
    with_cov = R.build_pdf(_sc(), integ, language, coverage=_cov())
    without = R.build_pdf(_sc(), integ, language)
    assert with_cov[:5] == b"%PDF-"
    assert without[:5] == b"%PDF-"


def test_build_pdf_renders_coverage_section_only_with_coverage(monkeypatch):
    """PDF content streams are compressed, so the section cannot be matched
    as literal bytes — pin it with a call-through spy (P13 review): the real
    _coverage_section runs exactly once with the coverage + language, and
    never on a without-coverage build."""
    import app.skills.inspector_report.scripts.pdf_builder as pdf_builder

    calls = []
    real_section = pdf_builder._coverage_section

    def spy(doc, cov, lang):
        calls.append((cov, lang))
        return real_section(doc, cov, lang)

    monkeypatch.setattr(pdf_builder, "_coverage_section", spy)

    integ = _summarize_integrity([])
    pdf = R.build_pdf(_sc(), integ, "en", coverage=_cov())
    assert pdf[:5] == b"%PDF-"
    assert len(calls) == 1
    assert calls[0][1] == "en"

    calls.clear()
    plain = R.build_pdf(_sc(), integ, "en")
    assert plain[:5] == b"%PDF-"
    assert calls == []  # no coverage -> the section never renders


# ── P13 adversarial-review pins ──────────────────────────────────────────────


def test_coverage_union_not_double_subtraction():
    """A silence/HR skip ALWAYS follows an ask for the same question (the
    engine speaks, then skips), so asked and skipped overlap. The untagged
    count must subtract the UNION — the pre-review formula planned - asked
    - skips double-subtracted the ask-then-skipped question and silently
    hid the questions the session never reached."""
    transcript = [
        {"role": "agent", "content": "Q1?", "kind": "ask", "question_id": "qa-1"},
        {"role": "candidate", "content": "A hash map.",
         "kind": "answer", "question_id": "qa-1"},
        {"role": "agent", "content": "Q2?", "kind": "ask", "question_id": "qa-2"},
        {"role": "agent", "content": "Let's move on.",
         "kind": "skip", "question_id": "qa-2", "by": "engine"},
    ]
    cov = _summarize_coverage(_req(phases=_phases(), transcript=transcript))
    assert cov.asked == 2
    assert cov.skipped_silence == 1
    # quiz-1 + qa-3 never tagged — qa-2 counts ONCE despite ask + skip
    assert cov.unaccounted == 2
    md = R.build_markdown(_sc(), _summarize_integrity([]), coverage=cov)
    assert "2 planned question(s) have no ask/skip tag" in md


def test_coverage_junk_question_items_degrade():
    """Loose phases degrade everywhere the schema comment promises: a
    non-list ``questions`` value and non-dict question items are skipped,
    not crashed on (the pre-review rollup raised AttributeError on a
    string item)."""
    req = _req(
        phases=[
            {"kind": "qa", "questions": "not-a-list"},
            {
                "kind": "quiz",
                "questions": ["junk-string", 5, {"id": "quiz-1", "text": "Big-O?"}],
            },
        ]
    )
    cov = _summarize_coverage(req)
    assert cov.planned == 1  # only quiz-1 carries an id
    assert cov.unaccounted == 1  # quiz-1 itself has no ask/skip tag


def test_get_coverage_report_tool_output_pinned():
    """The tool's output STRING is the guidance the LLM actually scores
    against (prompt Step 5) — pin it (P13 review): counts, skip markers
    with the by-source, the union-based unaccounted note, and the honest
    no-phases message."""
    transcript = [
        {"role": "agent", "content": "Q1?", "kind": "ask", "question_id": "qa-1"},
        {"role": "candidate", "content": "A hash map.",
         "kind": "answer", "question_id": "qa-1"},
        {"role": "agent", "content": "Q2?", "kind": "ask", "question_id": "qa-2"},
        {"role": "agent", "content": "Let's move on.",
         "kind": "skip", "question_id": "qa-2", "by": "engine"},
        {"role": "agent", "content": "Per HR.",
         "kind": "skip", "question_id": "qa-3", "by": "hr"},
    ]
    req = _req(phases=_phases(), transcript=transcript)
    integ = _summarize_integrity([])
    cov = _summarize_coverage(req)
    tools, _result = make_inspector_tools(req, integ, cov)
    tool = [t for t in tools if t.name == "get_coverage_report"][0]
    out = asyncio.run(tool.invoke(skip_parsing=True))
    assert "Planned questions (quiz/qa): 4" in out
    assert "Asked: 2" in out
    assert "Skipped by silence (engine): 1" in out
    assert "Skipped by HR: 1" in out
    assert "qa-2 (silence)" in out
    assert "qa-3 (HR)" in out
    assert "1 planned question(s) have no ask/skip tag" in out  # quiz-1
    assert "no evidence observed" in out

    # no phases on the request: the honest not-tracked message
    tools_none, _ = make_inspector_tools(_req(), integ, None)
    tool_none = [t for t in tools_none if t.name == "get_coverage_report"][0]
    assert "coverage is not tracked" in asyncio.run(
        tool_none.invoke(skip_parsing=True)
    )
