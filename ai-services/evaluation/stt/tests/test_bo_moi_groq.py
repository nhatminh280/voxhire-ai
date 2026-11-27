"""Groq runner for the new sets (FLEURS vi, vi-asr-tech-test): `it` mode, no prompts.json, and the run_bo_moi driver."""
import json
import wave

import pytest

import prepare
import run_bo_moi
import run_groq


def _write_wav(path, seconds):
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(16000)
        w.writeframes(b"\0\0" * int(16000 * seconds))


def _stt_dir(tmp_path, sets):
    """Fake stt dir: manifest.<set>.jsonl + data/<set>/clean/<id>.wav; `sets` = {set: [durations in s]}."""
    for s, durs in sets.items():
        rows = []
        for i, d in enumerate(durs):
            rows.append({"id": f"{s}-{i}", "set": s, "source_id": str(i), "text": "x", "duration_s": d})
            _write_wav(prepare.wav_path(s, f"{s}-{i}", "clean", tmp_path / "data"), d)
        (tmp_path / f"manifest.{s}.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    return tmp_path


# ---------- prompt_kind ----------

def test_prompt_kind_it_mode_for_any_set():
    for s in ("vimedcss", "nonspeech", "fleurs", "techtest"):
        assert run_groq.prompt_kind("it", s) == "it-fixed"


@pytest.mark.parametrize("mode, set_name, expected", [
    ("plain", "vimedcss", None), ("plain", "nonspeech", None), ("plain", "fleurs", None),
    ("vocab", "vimedcss", "oracle"), ("vocab", "nonspeech", "it-fixed"), ("vocab", "fleurs", "it-fixed"),
    ("vocabnat", "vimedcss", "oracle-nat"), ("vocabnat", "nonspeech", "it-fixed"), ("vocabnat", "fleurs", "it-fixed"),
])
def test_prompt_kind_old_values_unchanged(mode, set_name, expected):
    assert run_groq.prompt_kind(mode, set_name) == expected


def test_modes_tuple_unchanged():
    assert run_groq.MODES == ("plain", "vocab", "vocabnat")  # report.py iterates it; `it` is only a CLI choice


# ---------- estimate / cap ----------

def test_estimate_total_uses_10s_minimum_and_prices(tmp_path):
    stt = _stt_dir(tmp_path, {"fleurs": [2, 4, 12]})
    rows = run_bo_moi.estimate_jobs([("groq-turbo", "fleurs", "plain"), ("groq-v3", "fleurs", "plain")], stt)
    assert [r["requests"] for r in rows] == [3, 3]
    assert [r["billed_s"] for r in rows] == [32.0, 32.0]  # 10 + 10 + 12
    assert rows[0]["usd"] == pytest.approx(32 / 3600 * 0.04)
    assert rows[1]["usd"] == pytest.approx(32 / 3600 * 0.111)
    assert run_bo_moi.total_usd(rows) == pytest.approx(32 / 3600 * (0.04 + 0.111))


def test_jobs_cover_both_configs_and_three_runs_each():
    assert len(run_bo_moi.JOBS) == 6
    for c in ("groq-turbo", "groq-v3"):
        assert [(s, m) for cfg, s, m in run_bo_moi.JOBS if cfg == c] == [
            ("fleurs", "plain"), ("techtest", "plain"), ("techtest", "it")]


def test_over_cap_aborts_before_any_request(tmp_path, monkeypatch, capsys):
    stt = _stt_dir(tmp_path, {"fleurs": [2, 4, 12], "techtest": [5]})
    monkeypatch.setattr(run_bo_moi, "STT_DIR", stt)
    monkeypatch.setattr(run_groq, "COST_CAP_USD", 0.0001)
    calls = []
    monkeypatch.setattr(run_bo_moi.subprocess, "run", lambda *a, **k: calls.append(a))
    assert run_bo_moi.main([]) == 1
    assert calls == []
    assert "TOTAL" in capsys.readouterr().out


def test_dry_run_prints_table_and_runs_nothing(tmp_path, monkeypatch, capsys):
    stt = _stt_dir(tmp_path, {"fleurs": [2, 4, 12], "techtest": [5]})
    monkeypatch.setattr(run_bo_moi, "STT_DIR", stt)
    calls = []
    monkeypatch.setattr(run_bo_moi.subprocess, "run", lambda *a, **k: calls.append(a))
    assert run_bo_moi.main(["--dry-run"]) == 0
    assert calls == []
    out = capsys.readouterr().out
    assert "groq-turbo" in out and "groq-v3" in out and "TOTAL" in out


def test_config_narrows_jobs_but_prints_full_total(tmp_path, monkeypatch, capsys):
    stt = _stt_dir(tmp_path, {"fleurs": [2, 4, 12], "techtest": [5]})
    monkeypatch.setattr(run_bo_moi, "STT_DIR", stt)
    calls = []

    class Done:
        returncode = 0

    monkeypatch.setattr(run_bo_moi.subprocess, "run", lambda cmd, **k: calls.append(cmd) or Done())
    assert run_bo_moi.main(["--config", "groq-turbo"]) == 0
    assert len(calls) == 3
    assert all(c[c.index("--config") + 1] == "groq-turbo" for c in calls)
    assert [(c[c.index("--mode") + 1], c[c.index("--out") + 1]) for c in calls] == [
        ("plain", "runs/bo-moi/fleurs"), ("plain", "runs/bo-moi/techtest"), ("it", "runs/bo-moi/techtest")]
    assert calls[0][calls[0].index("--manifest") + 1] == "manifest.fleurs.jsonl"
    out = capsys.readouterr().out
    assert "TOTAL (selected)" in out and "TOTAL (all 6 jobs)" in out


def test_cap_applies_to_the_full_plan_even_when_config_narrows(tmp_path, monkeypatch, capsys):
    stt = _stt_dir(tmp_path, {"fleurs": [2, 4, 12], "techtest": [5]})
    monkeypatch.setattr(run_bo_moi, "STT_DIR", stt)
    rows = run_bo_moi.estimate_jobs(run_bo_moi.JOBS, stt)
    turbo = run_bo_moi.total_usd([r for r, j in zip(rows, run_bo_moi.JOBS) if j[0] == "groq-turbo"])
    full = run_bo_moi.total_usd(rows)
    assert turbo < full
    monkeypatch.setattr(run_groq, "COST_CAP_USD", (turbo + full) / 2)  # narrowed total passes, full total does not
    calls = []
    monkeypatch.setattr(run_bo_moi.subprocess, "run", lambda *a, **k: calls.append(a))
    assert run_bo_moi.main(["--config", "groq-turbo"]) == 1
    assert calls == []
    assert "TOTAL (all 6 jobs)" in capsys.readouterr().out


def test_stops_at_first_failing_job(tmp_path, monkeypatch):
    stt = _stt_dir(tmp_path, {"fleurs": [2], "techtest": [5]})
    monkeypatch.setattr(run_bo_moi, "STT_DIR", stt)
    calls = []

    class Done:
        returncode = 3

    monkeypatch.setattr(run_bo_moi.subprocess, "run", lambda cmd, **k: calls.append(cmd) or Done())
    assert run_bo_moi.main(["--config", "groq-v3"]) == 3
    assert len(calls) == 1


# ---------- run_groq.main on the new sets ----------

def test_run_groq_does_not_write_prompts_json_for_new_sets(tmp_path, monkeypatch):
    stt = _stt_dir(tmp_path, {"fleurs": [2, 4]})
    out = tmp_path / "runs" / "bo-moi" / "fleurs"  # nested: main must create parents
    seen = []

    def fake_transcribe(base_url, key, model, path, prompt):
        seen.append(prompt)
        return {"text": "xin chào", "segments": []}, 0.1, 0

    monkeypatch.setattr(run_groq, "transcribe", fake_transcribe)
    monkeypatch.setattr(run_groq, "read_env", lambda keys: {k: "fake" for k in keys})
    monkeypatch.setattr(run_groq.time, "sleep", lambda s: None)
    monkeypatch.setattr(run_groq, "build_prompts", lambda *a, **k: pytest.fail("build_prompts must not run"))
    monkeypatch.setattr("sys.argv", ["run_groq.py", "--config", "groq-turbo", "--mode", "plain",
                                     "--manifest", str(stt / "manifest.fleurs.jsonl"), "--data", str(stt / "data"),
                                     "--out", str(out)])
    assert run_groq.main() == 0
    assert not (out / "prompts.json").exists()
    assert seen == [None, None]
    assert len((out / "groq-turbo-plain.jsonl").read_text().splitlines()) == 2


def test_it_mode_sends_the_fixed_it_prompt(tmp_path, monkeypatch):
    stt = _stt_dir(tmp_path, {"techtest": [2, 4]})
    out = tmp_path / "out"
    seen = []

    def fake_transcribe(base_url, key, model, path, prompt):
        seen.append(prompt)
        return {"text": "x", "segments": []}, 0.1, 0

    monkeypatch.setattr(run_groq, "transcribe", fake_transcribe)
    monkeypatch.setattr(run_groq, "read_env", lambda keys: {k: "fake" for k in keys})
    monkeypatch.setattr(run_groq.time, "sleep", lambda s: None)
    monkeypatch.setattr("sys.argv", ["run_groq.py", "--config", "groq-v3", "--mode", "it",
                                     "--manifest", str(stt / "manifest.techtest.jsonl"), "--data", str(stt / "data"),
                                     "--out", str(out)])
    assert run_groq.main() == 0
    assert seen == [run_groq.IT_PROMPT] * 2
    rows = [json.loads(l) for l in (out / "groq-v3-it.jsonl").read_text().splitlines()]
    assert {r["prompt_kind"] for r in rows} == {"it-fixed"} and {r["mode"] for r in rows} == {"it"}
