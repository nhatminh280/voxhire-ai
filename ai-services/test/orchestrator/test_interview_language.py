"""Session language helper and the English v10 / guard v1 prompts."""
import re

import pytest

from app.agents.interview_core.language import session_language
from app.agents.interview_core.prompts import (
    PROMPT_DIR,
    load_guard_prompt,
    load_interview_prompt,
)
from app.agents.interview_core.text import has_vietnamese_marks
from test.orchestrator.factories import make_spec, v2_ctx

PHASES = ("qa", "code")
_PLACEHOLDER = re.compile(r"\{[^{}\s]*\}")


def test_session_language_defaults_to_vi():
    ctx = v2_ctx().model_copy(update={"spec": None})
    assert session_language(ctx) == "vi"


def test_session_language_reads_spec():
    assert session_language(v2_ctx(make_spec(language="en"))) == "en"
    assert session_language(v2_ctx(make_spec(language="vi"))) == "vi"


@pytest.mark.parametrize("phase", PHASES)
def test_v10_english_prompts_load(phase):
    text = load_interview_prompt("v10", phase, "en")
    assert text.strip()
    assert "English" in text


def test_english_guard_prompt_loads():
    text = load_guard_prompt("v1", "en")
    assert text.strip()
    assert "English" in text


@pytest.mark.parametrize("phase", PHASES)
def test_english_prompts_have_no_vietnamese_marks(phase):
    assert not has_vietnamese_marks(load_interview_prompt("v10", phase, "en"))
    assert not has_vietnamese_marks(load_guard_prompt("v1", "en"))


@pytest.mark.parametrize("phase", PHASES)
def test_vi_prompt_unchanged(phase):
    assert load_interview_prompt("v10", phase) == load_interview_prompt("v10", phase, "vi")
    assert load_guard_prompt("v1") == load_guard_prompt("v1", "vi")


def test_missing_english_version_raises():
    with pytest.raises(ValueError, match="v5.*en"):
        load_interview_prompt("v5", "qa", "en")
    with pytest.raises(ValueError, match="v99"):
        load_guard_prompt("v99", "en")


@pytest.mark.parametrize(
    "rel",
    ["interview/v10/common.txt", "interview/v10/qa.txt", "interview/v10/code.txt", "guard/v1/system.txt"],
)
def test_placeholder_parity(rel):
    vi = (PROMPT_DIR / rel).read_text(encoding="utf-8")
    kind, version, name = rel.split("/")
    en = (PROMPT_DIR / kind / version / "en" / name).read_text(encoding="utf-8")
    assert set(_PLACEHOLDER.findall(en)) == set(_PLACEHOLDER.findall(vi))
