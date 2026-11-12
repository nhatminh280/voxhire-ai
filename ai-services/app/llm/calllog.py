"""Append-only JSONL writer for LLM call logs, safe under threads."""

import threading
from pathlib import Path

from app.contracts import LlmCallLog


class CallLogger:
    """Writes one JSON line per call; optionally drops prompt and answer."""

    def __init__(self, path: str | Path, log_content: bool):
        self._path = Path(path)
        self._log_content = log_content
        self._lock = threading.Lock()

    def write(self, entry: LlmCallLog) -> None:
        """Append `entry` as one line (Vietnamese kept readable, UTF-8)."""
        if not self._log_content:
            # The error text can echo the model's answer or the input (pydantic
            # "input_value", "first 200 chars"): keep only the exception type.
            entry = entry.model_copy(
                update={
                    "request_messages": None,
                    "response_text": None,
                    "error": entry.error_type if entry.error else None,
                }
            )
        line = entry.model_dump_json() + "\n"
        with self._lock:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            with self._path.open("a", encoding="utf-8") as f:
                f.write(line)
