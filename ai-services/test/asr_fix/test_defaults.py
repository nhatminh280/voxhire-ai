"""Mặc định của lớp sửa lỗi ASR khớp với kết quả đã qua cổng (ket-qua.md): lớp 1 + lớp 2, không lớp 3."""
import os

import pytest

from app.config import Settings


@pytest.fixture
def defaults(monkeypatch) -> Settings:
    for name in [n for n in os.environ if n.upper().startswith("ASR_FIX_")]:
        monkeypatch.delenv(name)  # a shell or CI variable must not hide a changed default
    return Settings(_env_file=None)  # never read .env


def test_defaults_match_ket_qua(defaults):
    # layer 1 + layer 2 on (user decision 13/11 after the live gate)
    assert defaults.asr_fix_enabled is True
    assert defaults.asr_fix_whisper_prompt == "natural"
    # layer 3 stays off: no model means no corrector is built
    assert defaults.asr_fix_llm_model == ""
    assert defaults.asr_fix_vi_fixes is False
    # the rest are the values the gate runs used
    assert defaults.asr_fix_llm_base_url == "https://api.groq.com/openai/v1"
    assert defaults.asr_fix_llm_api_key_env == "STT_VI_API_KEY"
    assert defaults.asr_fix_llm_json_mode == "object"
    assert defaults.asr_fix_llm_timeout_s == 0.8
    assert defaults.asr_fix_llm_price_in_per_m == 1.0
    assert defaults.asr_fix_llm_price_out_per_m == 1.0
    assert defaults.asr_fix_llm_budget_usd == 0.05
    assert defaults.asr_fix_llm_extra_body == {}


def test_default_settings_build_a_fixer_without_layer_3(defaults, monkeypatch):
    from app.agents.interview import agent as agent_mod
    from app.asr_fix.fixer import AsrFixer

    monkeypatch.setattr(agent_mod, "settings", defaults)
    fixer = agent_mod._build_asr_fixer("vi")
    assert isinstance(fixer, AsrFixer) and fixer._corrector is None
    assert agent_mod._build_asr_fixer("en") is None  # English sessions are not touched
