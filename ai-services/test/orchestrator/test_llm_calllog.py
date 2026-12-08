"""CallLogger: no candidate text by default, size-based rotation."""

from pathlib import Path

from app.contracts import LlmCallLog
from app.llm.calllog import CallLogger
from app.llm.settings import LlmSettings, load_settings

REPO = Path(__file__).resolve().parents[3]


def _entry(**over) -> LlmCallLog:
    data = dict(
        ts=1.0, interview_id="iv1", agent="interview", base_url="http://x",
        model="m", result_type="Q", ttft_s=0.1, total_s=0.5,
        input_tokens=10, output_tokens=5, cost_usd=0.001,
        cost_source="provider", ok=True, error_type=None, error=None,
        request_messages=[{"role": "user", "content": "CV of Nguyen Van A"}],
        response_text="candidate answer",
    )
    data.update(over)
    return LlmCallLog(**data)


def test_rotates_when_over_max_bytes(tmp_path):
    log = CallLogger(tmp_path / "c.jsonl", log_content=False, max_bytes=300, backups=2)
    for _ in range(20):
        log.write(_entry())
    files = sorted(p.name for p in tmp_path.iterdir())
    assert files == ["c.jsonl", "c.jsonl.1", "c.jsonl.2"]
    assert all(p.stat().st_size <= 300 + 2000 for p in tmp_path.iterdir())


def test_entry_bigger_than_max_bytes_is_still_written(tmp_path):
    p = tmp_path / "c.jsonl"
    log = CallLogger(p, log_content=True, max_bytes=50, backups=1)
    log.write(_entry(response_text="a"))
    log.write(_entry(response_text="b" * 500))
    assert "b" * 500 in p.read_text(encoding="utf-8")
    assert (tmp_path / "c.jsonl.1").exists()
    assert not (tmp_path / "c.jsonl.2").exists()


def test_content_off_writes_no_free_text(tmp_path):
    p = tmp_path / "c.jsonl"
    err = _entry(ok=False, error_type="ValidationError", error="input_value='CV of Nguyen Van A'")
    CallLogger(p, log_content=False).write(err)
    text = p.read_text(encoding="utf-8")
    assert "Nguyen" not in text and "candidate answer" not in text
    assert "ValidationError" in text and '"input_tokens":10' in text


def test_content_dropped_by_default_settings():
    assert LlmSettings.model_fields["log_content"].default is False


def test_repo_config_does_not_log_content():
    assert load_settings(REPO / "configs/llm.toml").log_content is False


def test_rename_race_does_not_fail_write(tmp_path, monkeypatch):
    p = tmp_path / "c.jsonl"
    log = CallLogger(p, log_content=True, max_bytes=100, backups=2)
    log.write(_entry())

    def boom(self, target):
        raise FileNotFoundError("another process rotated it")

    monkeypatch.setattr(Path, "replace", boom)
    log.write(_entry(response_text="after race"))
    assert "after race" in p.read_text(encoding="utf-8")


def test_open_error_does_not_fail_write(tmp_path, monkeypatch):
    log = CallLogger(tmp_path / "c.jsonl", log_content=True)

    def boom(self, *a, **k):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(Path, "open", boom)
    log.write(_entry())
    log.write(_entry())  # repeated failures stay silent too
