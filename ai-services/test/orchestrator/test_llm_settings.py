"""Tests for per-agent LLM settings loading (no network, no keys)."""

from pathlib import Path

import pytest

from app.llm.errors import LlmConfigError
from app.llm.settings import load_settings

REPO_ROOT = Path(__file__).resolve().parents[3]

BASE = """
[defaults]
base_url = "https://example.test/v1"
api_key_env = "TEST_KEY"
model = "m-default"
timeout_s = 30

[agents.interview]
timeout_s = 10
model = "m-fast"

[prices."m-default"]
input_per_m = 0.2
output_per_m = 0.4
"""

PRICE_FAST = """
[prices."m-fast"]
input_per_m = 0.1
output_per_m = 0.3
"""


def _write(tmp_path: Path, text: str) -> Path:
    p = tmp_path / "llm.toml"
    p.write_text(text, encoding="utf-8")
    return p


def test_agent_section_overrides_defaults(tmp_path):
    p = _write(tmp_path, BASE + PRICE_FAST)
    s = load_settings(p).for_agent("interview")
    assert s.timeout_s == 10
    assert s.model == "m-fast"
    assert s.base_url == "https://example.test/v1"
    assert s.api_key_env == "TEST_KEY"


def test_missing_price_is_a_config_error(tmp_path):
    p = _write(tmp_path, BASE)
    with pytest.raises(LlmConfigError, match="m-fast"):
        load_settings(p)


def test_unknown_agent_is_a_config_error(tmp_path):
    p = _write(tmp_path, BASE + PRICE_FAST)
    with pytest.raises(LlmConfigError):
        load_settings(p).for_agent("nope")


def test_env_var_picks_the_config_file(tmp_path, monkeypatch):
    p = _write(tmp_path, BASE + PRICE_FAST + "\n[run]\nbudget_usd = 1.5\n")
    monkeypatch.setenv("LLM_CONFIG", str(p))
    assert load_settings().budget_usd == 1.5


def test_shipped_config_is_valid():
    s = load_settings(REPO_ROOT / "configs" / "llm.toml")
    assert set(s.agents) == {
        "planning", "assignment", "interview", "inspector",
        "coding_assistant", "interview_fallback", "guard", "cv_analysis", "suggest_questions",
        "rank_school", "rank", "rank_pair", "rank_jd",
    }
    assert s.budget_usd == 5.0
    suggest = s.for_agent("suggest_questions")  # the HR "AI suggest questions" button (gemma, thinking off)
    assert (suggest.model, suggest.temperature, suggest.max_tokens, suggest.timeout_s) == (
        "google/gemma-4-31b-it", 0.4, 1500, 20)
    assert suggest.first_token_timeout_s == 10
    assert suggest.extra_body == {"reasoning": {"enabled": False}}
    for name in ("rank_school", "rank", "rank_pair", "rank_jd"):  # candidate ranking: the model only reads, so the same answer every time
        r = s.for_agent(name)
        assert (r.model, r.temperature, r.extra_body) == (
            "google/gemma-4-31b-it", 0,
            {"reasoning": {"enabled": False},
             "provider": {"sort": "throughput", "ignore": ["inworld", "modal", "modelrun", "nextbit", "coreweave"]}})
    assert s.for_agent("interview").timeout_s == 10
    for name in ("planning", "assignment", "coding_assistant"):
        assert s.for_agent(name).timeout_s == 60
    # Inspector: one call writes every score of a long session (C1, 20/11); under the 300 s attempt timeout.
    inspector = s.for_agent("inspector")
    assert (inspector.timeout_s, inspector.max_tokens, inspector.temperature) == (180, 8192, 0)
    assert inspector.extra_body == {"reasoning": {"enabled": False}, "provider": {"ignore": ["nextbit", "coreweave"]}}
    for name in s.agents:
        a = s.for_agent(name)
        assert a.base_url == "https://openrouter.ai/api/v1"
        assert a.api_key_env == "OPENROUTER_API_KEY"


@pytest.mark.parametrize(
    "extra, bad",
    [
        ("\n[run]\nbudget = 1.0\n", "budget"),
        ("\n[agents.interview2]\ntimout_s = 10\n", "timout_s"),
        ("\n[defaults2]\nx = 1\n", "defaults2"),
        ("\n[prices.\"m-x\"]\ninput_per_m = 1\noutput_per_m = 1\nfoo = 2\n",
         "foo"),
    ],
)
def test_config_typos_are_rejected_by_name(tmp_path, extra, bad):
    p = _write(tmp_path, BASE + PRICE_FAST + extra)
    with pytest.raises(LlmConfigError, match=bad):
        load_settings(p)


def test_typo_in_an_agent_section_is_rejected(tmp_path):
    p = _write(
        tmp_path,
        BASE.replace("timeout_s = 10", "timout_s = 10") + PRICE_FAST,
    )
    with pytest.raises(LlmConfigError, match="timout_s"):
        load_settings(p)


def test_typo_in_defaults_is_rejected(tmp_path):
    p = _write(
        tmp_path,
        BASE.replace('timeout_s = 30', 'timeout = 30') + PRICE_FAST,
    )
    with pytest.raises(LlmConfigError, match="timeout"):
        load_settings(p)


def test_shipped_interview_has_reasoning_off():
    a = load_settings(REPO_ROOT / "configs" / "llm.toml").for_agent(
        "interview"
    )
    assert a.extra_body == {"reasoning": {"enabled": False}}
    assert a.max_tokens == 512


def test_shipped_config_has_fallback_and_guard():
    s = load_settings(REPO_ROOT / "configs" / "llm.toml")
    assert s.for_agent("interview").first_token_timeout_s == 4
    fb = s.for_agent("interview_fallback")
    assert fb.model == "minimax/minimax-m3"
    assert (fb.timeout_s, fb.first_token_timeout_s, fb.max_tokens) == (
        10, 4, 512)
    assert fb.extra_body == {"reasoning": {"enabled": False}}
    g = s.for_agent("guard")
    assert g.model == "google/gemma-4-31b-it"
    assert (g.temperature, g.max_tokens) == (0, 200)
    assert (g.timeout_s, g.first_token_timeout_s) == (6, 3)
    assert g.extra_body == {"reasoning": {"enabled": False}}
    assert s.prices["minimax/minimax-m3"].input_per_m == 0.30
    assert s.prices["minimax/minimax-m3"].output_per_m == 1.20
    assert s.prices["google/gemini-3.1-flash-lite"].input_per_m == 0.25
    assert s.prices["google/gemini-3.1-flash-lite"].output_per_m == 1.50
    assert s.for_agent("planning").first_token_timeout_s is None
