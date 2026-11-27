"""R7/B7: the Assignment prompt follows the session language (JD inference until the BE sends it)."""
from app.agents.assignment import agent as agent_mod
from app.agents.assignment.agent import run_assignment_agent
from app.agents.assignment.domain.language import infer_language, resolve_language
from app.agents.assignment.domain.prompts import build_user_prompt
from app.schemas.assignment import AssignmentRequest

from test.assignment.test_multi_problem import FakeOne

VI_JD = "Tuyển Backend Intern (Python): xây dựng API, làm việc với cơ sở dữ liệu PostgreSQL."
EN_JD = "Backend Intern (Python) at Công ty ABC: build REST APIs and work with PostgreSQL databases."
VI_RULE = (
    "OUTPUT LANGUAGE: Vietnamese. Write the title, statement, summary and every explanation for the "
    "candidate in Vietnamese. Keep code, identifiers, function and library names, starter code and "
    "test_cases exactly as code (English)."
)


def req(**kw) -> AssignmentRequest:
    return AssignmentRequest(interview_id="iv-1", **kw)


def test_infer_language():
    assert infer_language(VI_JD) == "vi" and infer_language(EN_JD) == "en" and infer_language("", None) == "en"


def test_explicit_language_wins():
    assert resolve_language(req(language="en", jd_text=VI_JD)) == "en"
    assert resolve_language(req(language="vi-VN", jd_text=EN_JD)) == "vi"
    assert resolve_language(req(language="fr", jd_text=VI_JD)) == "vi"  # unsupported -> infer


def test_vietnamese_prompt_has_language_rule():
    p = build_user_prompt(req(jd_text=VI_JD))
    assert "OUTPUT LANGUAGE: Vietnamese" in p
    lines = p.splitlines()
    i = next(n for n, line in enumerate(lines) if line.startswith("DIFFICULTY"))
    assert lines[i + 1] == VI_RULE  # right after the DIFFICULTY line


def test_english_prompt_unchanged():
    p = build_user_prompt(req(jd_text=EN_JD))
    assert "OUTPUT LANGUAGE" not in p and p == build_user_prompt(req(jd_text=EN_JD, language="en"))


def test_english_prompt_is_byte_identical_to_before():
    # pin: the exact pre-R7 text (nothing added, nothing moved) for a non-Vietnamese request
    expected = (
        "Design an assignment for the following candidate and role.\n\n"
        "INTERVIEW_ID: iv-1\nPOSITION: Unspecified\nTRACK (if forced): decide yourself\n"
        "CODING_MODE (if forced): decide yourself\nLEVEL (if known): infer from CV\n"
        "DIFFICULTY (if forced): decide yourself\n\n"
        "=== ASSIGNMENT BRIEF (from Planning Agent — HONOR its ASSIGNMENT DIRECTIVE) ===\n"
        "Not provided — decide the assignment yourself.\n\n"
        "=== JOB DESCRIPTION ===\nNot provided.\n\n"
        "=== CANDIDATE CV (markdown) ===\nNot provided.\n\n"
        "=== SPECIAL REQUIREMENTS FROM HR ===\nNone specified.\n\n"
        "Follow the workflow and produce the tailored Assignment."
    )
    assert build_user_prompt(req()) == expected


async def test_items_keep_language(monkeypatch):
    fake = FakeOne()
    monkeypatch.setattr(agent_mod, "_generate_one", fake)
    await run_assignment_agent(req(level="junior", position="Backend Dev", track="tech", language="vi"))
    assert len(fake.calls) == 2 and all(c.language == "vi" for c in fake.calls)
