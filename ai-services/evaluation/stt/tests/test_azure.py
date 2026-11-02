"""Azure runner: key hygiene, record format and cost cap. No network, no SDK needed."""
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

import run_azure
import run_groq

STT_DIR = Path(__file__).resolve().parents[1]


def test_azure_missing_key_exits_cleanly():
    env = {"PATH": "/usr/bin:/bin"}  # no AZURE_* at all
    p = subprocess.run([sys.executable, str(STT_DIR / "run_azure.py"), "--mode", "plain"],
                       capture_output=True, text=True, env=env, cwd=STT_DIR)
    assert p.returncode == 2
    assert "AZURE_SPEECH_KEY" in p.stderr and "AZURE_SPEECH_REGION" in p.stderr
    assert "Thiếu" in p.stderr  # clear Vietnamese message
    assert "Traceback" not in p.stderr


def test_missing_region_only_also_exits_2(monkeypatch):
    monkeypatch.setenv("AZURE_SPEECH_KEY", "k" * 32)
    monkeypatch.delenv("AZURE_SPEECH_REGION", raising=False)
    with pytest.raises(SystemExit) as e:
        run_azure.read_azure_env()
    assert e.value.code == 2


def test_missing_key_message_never_echoes_key(monkeypatch, capsys):
    monkeypatch.setenv("AZURE_SPEECH_KEY", "SECRETSECRETSECRET1234")
    monkeypatch.delenv("AZURE_SPEECH_REGION", raising=False)
    with pytest.raises(SystemExit):
        run_azure.read_azure_env()
    out = capsys.readouterr()
    assert "SECRETSECRETSECRET1234" not in out.out + out.err


def _result(text="xin chào FastAPI", offset=5_000_000, duration=25_000_000):
    # SDK result: offset/duration are in 100 ns ticks
    return SimpleNamespace(text=text, offset=offset, duration=duration, reason="RecognizedSpeech")


def test_segment_from_result_converts_ticks():
    seg = run_azure.segment_from_result(_result())
    assert seg == {"start": 0.5, "end": 3.0, "text": "xin chào FastAPI"}
    assert run_azure.segment_from_result(_result(text="  ")) is None  # NoMatch has empty text


def test_azure_record_has_groq_format_and_null_confidence():
    item = {"id": "vimedcss-x__noisy", "ref_id": "vimedcss-x", "set": "vimedcss", "cond": "noisy",
            "duration_s": 3.5, "prompt_kind": "oracle"}
    segs = [run_azure.segment_from_result(_result())]
    rec = run_azure.make_azure_record(item, "vocab", segs, 1.234567)
    groq = run_groq.make_record(item, "groq-v3", "vocab", {"text": "", "segments": [{}]}, 1.0, 0)
    assert set(rec) == set(groq)
    assert rec["config"] == "azure-vi" and rec["mode"] == "vocab" and rec["model"]
    assert rec["text"] == "xin chào FastAPI"
    s = rec["segments"][0]
    assert set(s) == set(run_groq.SEGMENT_KEYS)
    assert s["no_speech_prob"] is None and s["avg_logprob"] is None and s["compression_ratio"] is None
    assert rec["latency_s"] == pytest.approx(1.235, abs=1e-3)
    json.dumps(rec, ensure_ascii=False)


def test_azure_record_without_segments_is_empty():
    item = {"id": "nonspeech-001", "ref_id": "nonspeech-001", "set": "nonspeech", "cond": "clean",
            "duration_s": 9.0, "prompt_kind": None}
    rec = run_azure.make_azure_record(item, "plain", [], 0.5)
    assert rec["text"] == "" and rec["segments"] == []


def test_phrases_for_item():
    prompts = {"oracle_terms_in_prompt": ["virus", "gen"], "it_prompt": run_groq.IT_PROMPT}
    assert run_azure.phrases_for({"set": "vimedcss"}, "plain", prompts) == []
    assert run_azure.phrases_for({"set": "vimedcss"}, "vocab", prompts) == ["virus", "gen"]
    it = run_azure.phrases_for({"set": "nonspeech"}, "vocab", prompts)
    assert it == run_azure.IT_TERMS
    # the IT terms are exactly what the Groq IT prompt mentions
    assert all(t in run_groq.IT_PROMPT for t in it)


def test_cost_is_per_second_without_minimum():
    assert run_azure.azure_cost_usd([3.0, 3.0, 30.0]) == pytest.approx(36.0 / 3600 * run_azure.AZURE_USD_PER_HOUR)
    assert run_azure.azure_cost_usd([]) == 0.0


def _manifest_with_audio(tmp_path, rid="nonspeech-001"):
    """Manifest with one non-speech row and its (empty) wav, so the pre-flight audio check passes."""
    (tmp_path / "m.jsonl").write_text(json.dumps({"id": rid, "set": "nonspeech", "kind": "silence_digital"}) + "\n")
    wav = tmp_path / "data" / "nonspeech" / "clean" / f"{rid}.wav"
    wav.parent.mkdir(parents=True, exist_ok=True)
    wav.write_bytes(b"")
    return ["--manifest", str(tmp_path / "m.jsonl"), "--data", str(tmp_path / "data")]


def test_cap_blocks_run(monkeypatch, tmp_path, capsys):
    extra = _manifest_with_audio(tmp_path)
    items = [{"id": "nonspeech-001", "ref_id": "nonspeech-001", "set": "nonspeech", "cond": "clean",
              "path": tmp_path / "x.wav", "duration_s": 3600.0, "prompt_kind": None}]
    monkeypatch.setattr(run_groq, "build_items", lambda *a, **k: items)
    monkeypatch.setattr(run_azure, "AZURE_USD_PER_HOUR", 10.0)  # 1 h of audio = 10 USD > cap
    rc = run_azure.main(["--mode", "plain", "--dry-run"] + extra)
    assert rc == 1
    assert "trần" in capsys.readouterr().out


def test_dry_run_prints_estimate_and_needs_no_key(monkeypatch, tmp_path, capsys):
    extra = _manifest_with_audio(tmp_path, "n")
    items = [{"id": "n", "ref_id": "n", "set": "nonspeech", "cond": "clean", "path": tmp_path / "x.wav",
              "duration_s": 1800.0, "prompt_kind": None}]
    monkeypatch.setattr(run_groq, "build_items", lambda *a, **k: items)
    monkeypatch.delenv("AZURE_SPEECH_KEY", raising=False)
    monkeypatch.delenv("AZURE_SPEECH_REGION", raising=False)
    assert run_azure.main(["--mode", "vocab", "--dry-run"] + extra) == 0
    out = capsys.readouterr().out
    assert "ước tính" in out and "0.5000" in out  # 0.5 h x 1.00 USD/h


def test_missing_audio_gives_friendly_message(monkeypatch, tmp_path, capsys):
    (tmp_path / "m.jsonl").write_text(json.dumps({"id": "nonspeech-001", "set": "nonspeech"}) + "\n")
    rc = run_azure.main(["--mode", "plain", "--dry-run", "--manifest", str(tmp_path / "m.jsonl"), "--data", str(tmp_path / "none")])
    assert rc == 2
    assert "prepare.py" in capsys.readouterr().err


def test_missing_manifest_gives_friendly_message(tmp_path, capsys):
    assert run_azure.main(["--mode", "plain", "--dry-run", "--manifest", str(tmp_path / "nope.jsonl")]) == 2
    assert "prepare.py" in capsys.readouterr().err


def test_missing_sdk_gives_friendly_message(monkeypatch, tmp_path, capsys):
    extra = _manifest_with_audio(tmp_path)
    monkeypatch.setenv("AZURE_SPEECH_KEY", "k" * 32)
    monkeypatch.setenv("AZURE_SPEECH_REGION", "southeastasia")
    monkeypatch.setitem(sys.modules, "azure.cognitiveservices.speech", None)  # makes the import raise ImportError
    assert run_azure.main(["--mode", "plain"] + extra) == 2
    err = capsys.readouterr().err
    assert "Azure Speech SDK" in err and "Traceback" not in err


def test_resume_ignores_blank_lines(monkeypatch, tmp_path):
    extra = _manifest_with_audio(tmp_path)
    monkeypatch.setenv("AZURE_SPEECH_KEY", "k" * 32)
    monkeypatch.setenv("AZURE_SPEECH_REGION", "southeastasia")
    mk = lambda i: {"id": i, "ref_id": i, "set": "nonspeech", "cond": "clean", "path": tmp_path / f"{i}.wav",  # noqa: E731
                    "duration_s": 5.0, "prompt_kind": None}
    monkeypatch.setattr(run_groq, "build_items", lambda *a, **k: [mk("a"), mk("b")])
    monkeypatch.setattr(run_azure, "recognize", lambda *a, **k: ([], 0.1))  # no network
    out = tmp_path / "out"
    out.mkdir()
    done = run_azure.make_azure_record(mk("a"), "plain", [], 0.2)
    (out / "azure-vi-plain.jsonl").write_text(json.dumps(done) + "\n\n   \n")  # blank lines must not crash json.loads
    assert run_azure.main(["--mode", "plain", "--out", str(out)] + extra) == 0
    rows = [json.loads(l) for l in (out / "azure-vi-plain.jsonl").read_text().splitlines()]
    assert [r["id"] for r in rows] == ["a", "b"] and all("error" not in r for r in rows)
