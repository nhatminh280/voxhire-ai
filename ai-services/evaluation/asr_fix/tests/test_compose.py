"""compose-asr-on.yml: the overlay of the live gate sets only the chosen ASR fix config (layers 1 + 2)."""
import pathlib

import yaml

from app.config import Settings

OVERLAY = pathlib.Path(__file__).parents[1] / "compose-asr-on.yml"


def test_overlay_sets_only_the_chosen_config():
    doc = yaml.safe_load(OVERLAY.read_text())
    assert set(doc) == {"services"} and set(doc["services"]) == {"interview-agent", "orchestrator"}
    agent = doc["services"]["interview-agent"]["environment"]
    assert agent == {"ASR_FIX_ENABLED": "true", "ASR_FIX_WHISPER_PROMPT": "natural"}  # layer 3 stays at its defaults
    assert doc["services"]["orchestrator"]["environment"] == {"ORCHESTRATOR_ASR_LOG_ROUTE": "1"}


def test_overlay_names_are_real_settings():
    agent = yaml.safe_load(OVERLAY.read_text())["services"]["interview-agent"]["environment"]
    for name in agent:
        assert name.lower() in Settings.model_fields, name


OFF_OVERLAY = OVERLAY.with_name("compose-asr-off.yml")


def test_off_overlay_turns_the_fix_off():
    # mặc định đã bật (d4c09d2), nên đường gốc của bộ live cần file chồng tắt cờ rõ ràng
    doc = yaml.safe_load(OFF_OVERLAY.read_text())
    assert set(doc) == {"services"} and set(doc["services"]) == {"interview-agent"}
    agent = doc["services"]["interview-agent"]["environment"]
    assert agent == {"ASR_FIX_ENABLED": "false", "ASR_FIX_WHISPER_PROMPT": "off"}
    assert Settings(_env_file=None, asr_fix_enabled=agent["ASR_FIX_ENABLED"],
                    asr_fix_whisper_prompt=agent["ASR_FIX_WHISPER_PROMPT"]).asr_fix_enabled is False
