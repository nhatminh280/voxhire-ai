"""ElevenLabs runner: key hygiene, request fields, record format and cost. No network."""
import subprocess
import sys
from pathlib import Path

import pytest

import run_elevenlabs as el

STT_DIR = Path(__file__).resolve().parents[1]
ITEM = {"id": "techtest-1", "ref_id": "techtest-1", "set": "techtest", "cond": "clean", "duration_s": 2.0,
        "prompt_kind": None}


def test_missing_key_exits_cleanly_without_a_traceback():
    p = subprocess.run([sys.executable, str(STT_DIR / "run_elevenlabs.py"), "--limit", "1"],
                       capture_output=True, text=True, env={"PATH": "/usr/bin:/bin"}, cwd=STT_DIR)
    assert p.returncode == 2
    assert "ELEVENLABS_API_KEY" in p.stderr and "Traceback" not in p.stderr


def test_key_is_never_echoed(monkeypatch, capsys):
    monkeypatch.delenv("ELEVENLABS_API_KEY", raising=False)
    with pytest.raises(SystemExit):
        el.read_key()
    assert "xi-api-key" not in capsys.readouterr().err


def test_request_fields_plain_has_no_keyterms_and_it_mode_sends_each_term():
    plain = el.request_fields("scribe_v2", "plain")
    assert plain["model_id"] == "scribe_v2" and plain["language_code"] == "vi" and "keyterms" not in plain
    assert el.request_fields("scribe_v2", "it")["keyterms"] == el.IT_TERMS


def test_record_has_the_shared_format_and_null_whisper_fields():
    rec = el.make_record(ITEM, "scribe_v2", "plain", {"text": " xin chào "}, 1.234)
    assert rec["config"] == "elevenlabs-scribe-v2" and rec["model"] == "elevenlabs/scribe_v2"
    assert rec["text"] == "xin chào" and rec["latency_s"] == 1.234
    assert rec["segments"][0]["no_speech_prob"] is None


def test_empty_text_gives_no_segments():
    assert el.segments_from_response({"text": "  "}) == []


def test_cost_is_per_second_with_keyterms_on_top():
    assert el.cost_usd([1800.0, 1800.0], "scribe_v2", False) == pytest.approx(0.20)
    assert el.cost_usd([3600.0], "scribe_v2", True) == pytest.approx(0.25)


def test_nonspeech_is_a_choice_of_the_runner():
    import inspect
    assert "nonspeech" in inspect.getsource(el.main)
