"""run_stt.py: đo lớp 1 (prompt Whisper) trên STT; mọi lời gọi STT trong test đều là hàm giả."""
import json

import pytest

import cost
import manifests
import run_stt
import stt_call
from app.asr_fix.prompt import build_whisper_prompt, estimate_tokens

KEY = "gsk-TEST-SECRET-0123456789"


class FakeClock:
    """Đồng hồ giả: chỉ tiến khi `sleep` được gọi, nên mọi khoảng chờ đo được chính xác."""

    def __init__(self):
        self.now = 1000.0
        self.sleeps: list[float] = []

    def sleep(self, s):
        self.sleeps.append(s)
        self.now += s

    def monotonic(self):
        return self.now


@pytest.fixture
def env(tmp_path, monkeypatch):
    """3 câu tech-test giả có nhãn + file âm thanh giả; khoá/đường dẫn giả; không đụng .env thật."""
    manifest = tmp_path / "manifest.jsonl"
    labels = tmp_path / "labels.jsonl"
    audio = tmp_path / "audio"
    audio.mkdir()
    rows = [{"id": f"techtest-{i}", "text": f"câu số {i} nói về FastAPI và Redis", "duration_s": 4.0 + i} for i in range(3)]
    manifest.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    labels.write_text("".join(json.dumps({"id": r["id"], "terms": ["FastAPI", "Redis", f"Term{i}"], "checked": True}) + "\n"
                              for i, r in enumerate(rows)), encoding="utf-8")
    for r in rows:
        (audio / f"{r['id']}.wav").write_bytes(b"RIFF")
    monkeypatch.delenv("STT_VI_API_KEY", raising=False)
    monkeypatch.delenv("STT_VI_BASE_URL", raising=False)
    monkeypatch.setattr(stt_call, "read_env", lambda keys: {k: KEY if k.endswith("KEY") else "https://stt.example/v1" for k in keys})

    def argv(prompt="off", *extra):
        return ["--round", "r1", "--set", "techtest", "--prompt", prompt, "--stt-manifest", str(manifest),
                "--labels", str(labels), "--audio-dir", str(audio), "--out-dir", str(tmp_path / "runs"),
                "--ledger", str(tmp_path / "ledger.jsonl"), *extra]

    return {"argv": argv, "rows": rows, "tmp": tmp_path, "labels": labels, "manifest": manifest,
            "out": lambda prompt="off": tmp_path / "runs" / f"techtest-whisper-large-v3-{prompt}.jsonl",
            "ledger": tmp_path / "ledger.jsonl"}


def _ok(calls=None, clock=None):
    def fake(base_url, key, model, path, prompt):
        if calls is not None:
            calls.append({"id": path.stem, "prompt": prompt, "model": model, "key": key, "base_url": base_url,
                          "at": clock.now if clock else None})
        return {"text": f"chữ của {path.stem}"}, 1.5, 0
    return fake


def _jsonl(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def test_run_stt_dry_run_spends_nothing(env, monkeypatch, capsys):
    def boom(*a, **k):
        raise AssertionError("dry-run không được gọi STT hay đọc khoá")
    monkeypatch.setattr(stt_call, "transcribe", boom)
    monkeypatch.setattr(stt_call, "read_env", boom)
    env["ledger"].write_text(json.dumps({"kind": "x", "label": "y", "estimate": 0.5, "actual": 0.5}) + "\n")
    before = env["ledger"].read_bytes()
    assert run_stt.main(env["argv"]("list", "--dry-run")) == 0
    out = capsys.readouterr().out
    assert "3 request" in out and "USD" in out and "phút" in out
    assert env["ledger"].read_bytes() == before and not env["out"]("list").exists()


def test_run_stt_paces_requests(env, monkeypatch):
    clock, calls = FakeClock(), []
    monkeypatch.setattr(stt_call, "transcribe", _ok(calls, clock))
    assert run_stt.main(env["argv"]("off", "--rpm", "20"), sleep=clock.sleep, clock=clock.monotonic) == 0
    waits = [s for s in clock.sleeps if s > 0]
    assert len(calls) == 3 and len(waits) == 2 and all(w >= 3.0 for w in waits)
    assert all(b["at"] - a["at"] >= 3.0 for a, b in zip(calls, calls[1:]))


def test_run_stt_resumes_after_interruption(env, monkeypatch):
    clock, first = FakeClock(), []

    def dies_on_third(base_url, key, model, path, prompt):
        if len(first) == 2:
            raise KeyboardInterrupt
        first.append(path.stem)
        return {"text": "x"}, 1.0, 0

    monkeypatch.setattr(stt_call, "transcribe", dies_on_third)
    with pytest.raises(KeyboardInterrupt):
        run_stt.main(env["argv"]("off"), sleep=clock.sleep, clock=clock.monotonic)
    assert [r["id"] for r in _jsonl(env["out"]())] == first == ["techtest-0", "techtest-1"]
    assert len(_jsonl(env["ledger"])) == 1  # tiền đã chi cho 2 câu đầu vẫn vào sổ dù bị ngắt

    second = []
    monkeypatch.setattr(stt_call, "transcribe", _ok(second, clock))
    assert run_stt.main(env["argv"]("off"), sleep=clock.sleep, clock=clock.monotonic) == 0
    assert [c["id"] for c in second] == ["techtest-2"]  # chỉ làm nốt câu còn thiếu
    assert [r["id"] for r in _jsonl(env["out"]())] == ["techtest-0", "techtest-1", "techtest-2"]
    labels = [r["label"] for r in _jsonl(env["ledger"])]
    assert len(labels) == 2 and len(set(labels)) == 2  # mỗi lượt chi một dòng, nhãn không trùng


def test_run_stt_retries_error_rows_on_resume(env, monkeypatch):
    clock = FakeClock()

    def flaky(base_url, key, model, path, prompt):
        if path.stem == "techtest-1":
            raise RuntimeError("HTTP 500: boom")
        return {"text": "x"}, 1.0, 0

    monkeypatch.setattr(stt_call, "transcribe", flaky)
    run_stt.main(env["argv"]("off"), sleep=clock.sleep, clock=clock.monotonic)
    rows = _jsonl(env["out"]())
    assert [("error" in r) for r in rows] == [False, True, False]
    again = []
    monkeypatch.setattr(stt_call, "transcribe", _ok(again, clock))
    run_stt.main(env["argv"]("off"), sleep=clock.sleep, clock=clock.monotonic)
    assert [c["id"] for c in again] == ["techtest-1"]
    assert [r["id"] for r in _jsonl(env["out"]())] == ["techtest-0", "techtest-2", "techtest-1"]
    assert not any("error" in r for r in _jsonl(env["out"]()))


def test_run_stt_never_prints_the_key(env, monkeypatch, capsys):
    clock = FakeClock()

    def fails_then_ok(base_url, key, model, path, prompt):
        assert key == KEY
        if path.stem == "techtest-1":
            raise RuntimeError("HTTP 401: invalid key")
        return {"text": "x"}, 1.0, 0

    monkeypatch.setattr(stt_call, "transcribe", fails_then_ok)
    run_stt.main(env["argv"]("list"), sleep=clock.sleep, clock=clock.monotonic)
    run_stt.main(env["argv"]("list", "--dry-run"))
    seen = capsys.readouterr()
    for blob in (seen.out, seen.err, env["out"]("list").read_text(encoding="utf-8"), env["ledger"].read_text()):
        assert KEY not in blob


def test_run_stt_key_from_named_env_var(env, monkeypatch):
    monkeypatch.setenv("MY_KEY", "from-env-key")
    monkeypatch.setenv("MY_URL", "https://other.example/v1")
    monkeypatch.setattr(stt_call, "read_env", lambda keys: pytest.fail("đã có trong môi trường thì không đọc .env"))
    calls, clock = [], FakeClock()
    monkeypatch.setattr(stt_call, "transcribe", _ok(calls, clock))
    run_stt.main(env["argv"]("off", "--key-env", "MY_KEY", "--base-url-env", "MY_URL", "--limit", "1"),
                 sleep=clock.sleep, clock=clock.monotonic)
    assert calls[0]["key"] == "from-env-key" and calls[0]["base_url"] == "https://other.example/v1"


def test_run_stt_prompt_is_built_like_apply_fix_and_not_stored(env, monkeypatch):
    clock, calls = FakeClock(), []
    monkeypatch.setattr(stt_call, "transcribe", _ok(calls, clock))
    run_stt.main(env["argv"]("natural"), sleep=clock.sleep, clock=clock.monotonic)
    # cùng đường dựng từ vựng như apply_fix: manifests.vocab_for với cùng hồ sơ kit và pool nhãn
    _, profiles = manifests.load_kit(manifests.ASR_FIX_DIR / "kit")
    rows = manifests.techtest_rows(env["manifest"], env["labels"])
    pool = sorted({t for r in rows if r["labelled"] for t in r["terms"]})
    expected = [build_whisper_prompt(manifests.vocab_for(r, profiles, pool), "natural") for r in rows]
    assert [c["prompt"] for c in calls] == expected and all(expected)
    text = env["out"]("natural").read_text(encoding="utf-8")
    recs = _jsonl(env["out"]("natural"))
    assert [r["prompt_tokens_est"] for r in recs] == [estimate_tokens(p) for p in expected]
    assert all(r["prompt_kind"] == "natural" and r["model"] == "whisper-large-v3" and r["run_date"] for r in recs)
    assert all(not ({"prompt", "key"} & set(r)) for r in recs)
    assert not any(p in text for p in expected)  # chữ prompt không nằm trong file ra


def test_run_stt_off_sends_no_prompt(env, monkeypatch):
    clock, calls = FakeClock(), []
    monkeypatch.setattr(stt_call, "transcribe", _ok(calls, clock))
    run_stt.main(env["argv"]("off"), sleep=clock.sleep, clock=clock.monotonic)
    recs = _jsonl(env["out"]("off"))
    assert [c["prompt"] for c in calls] == [None] * 3
    assert all(r["prompt_tokens_est"] == 0 and r["prompt_kind"] is None and r["text"].startswith("chữ của") for r in recs)
    assert all(r["latency_s"] == 1.5 and r["duration_s"] and r["id"] for r in recs)


def test_run_stt_blocked_by_budget_before_any_call(env, monkeypatch):
    monkeypatch.setattr(stt_call, "transcribe", lambda *a, **k: pytest.fail("vượt trần thì không được gọi STT"))
    env["ledger"].write_text(json.dumps({"kind": "stt", "label": "cũ", "estimate": 1.9995, "actual": 1.9995}) + "\n")
    with pytest.raises(SystemExit):
        run_stt.main(env["argv"]("off"))
    assert not env["out"]().exists()


def test_run_stt_records_ledger_row(env, monkeypatch):
    clock = FakeClock()
    monkeypatch.setattr(stt_call, "transcribe", _ok(None, clock))
    run_stt.main(env["argv"]("off"), sleep=clock.sleep, clock=clock.monotonic)
    (row,) = _jsonl(env["ledger"])
    want = cost.stt_cost([4.0, 5.0, 6.0])
    assert row["kind"] == "stt" and row["label"] == "r1/techtest-whisper-large-v3-off"
    assert row["estimate"] == pytest.approx(want) and row["actual"] == pytest.approx(want)


def test_run_stt_unknown_model_needs_a_price(env, monkeypatch):
    monkeypatch.setattr(stt_call, "transcribe", lambda *a, **k: pytest.fail("không có giá thì không chạy"))
    with pytest.raises(SystemExit):
        run_stt.main(env["argv"]("off", "--model", "tu-host-v3"))
    clock = FakeClock()
    monkeypatch.setattr(stt_call, "transcribe", _ok(None, clock))
    run_stt.main(env["argv"]("off", "--model", "tu-host-v3", "--usd-per-hour", "0"), sleep=clock.sleep, clock=clock.monotonic)
    assert (env["tmp"] / "runs" / "techtest-tu-host-v3-off.jsonl").exists()


def test_retry_after_is_honoured():
    assert stt_call._retry_after({"retry-after": "30"}, 0) == 30.5
    assert stt_call._retry_after({}, 3) == 8.0
    assert stt_call.transcribe.__module__ == "stt_call"


def test_copy_header_names_source_and_head():
    first = (run_stt.ASR_FIX_DIR / "stt_call.py").read_text(encoding="utf-8").splitlines()[0]
    assert first == "# chép từ evaluation/stt/run_groq.py @ 001df4b, không sửa logic"
