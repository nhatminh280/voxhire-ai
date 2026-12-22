"""Append-only JSONL writer for LLM call logs, safe under threads."""

import logging
import threading
from pathlib import Path

from app import tracing
from app.contracts import LlmCallLog

logger = logging.getLogger(__name__)


class CallLogger:
    """Writes one JSON line per call; optionally drops prompt and answer."""

    def __init__(
        self,
        path: str | Path,
        log_content: bool,
        max_bytes: int = 20_000_000,
        backups: int = 2,
    ):
        self._path = Path(path)
        self._log_content = log_content
        self._max_bytes = max_bytes
        self._backups = backups
        self._lock = threading.Lock()
        self._warned = False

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
            # A log side effect must never fail the (paid) LLM call that
            # produced it: disk full, permissions, a lost rotation race.
            try:
                self._path.parent.mkdir(parents=True, exist_ok=True)
                self._rotate_if_needed(len(line.encode("utf-8")))
                with self._path.open("a", encoding="utf-8") as f:
                    f.write(line)
            except OSError as exc:
                if not self._warned:  # once, so a full disk cannot flood logs
                    self._warned = True
                    logger.warning("LLM call log write failed: %s", exc)
        tracing.record_llm_call(entry)  # same privacy as the line above; a no-op unless TRACING_ENABLED

    def _rotate_if_needed(self, incoming: int) -> None:
        """Shift `.k` to `.k+1` and the live file to `.1` when it would overflow.

        Caller holds the lock. Several processes may share the file; rename is
        atomic, so the worst case is one early rotation. An entry larger than
        `max_bytes` still goes to the fresh file (rotate first, then write).
        """
        try:
            size = self._path.stat().st_size
        except FileNotFoundError:
            return
        if size == 0 or size + incoming <= self._max_bytes:
            return
        try:
            if self._backups < 1:
                self._path.unlink(missing_ok=True)
                return
            for k in range(self._backups - 1, 0, -1):
                src = self._path.with_name(f"{self._path.name}.{k}")
                if src.exists():
                    src.replace(
                        self._path.with_name(f"{self._path.name}.{k + 1}")
                    )
            self._path.replace(self._path.with_name(f"{self._path.name}.1"))
        except OSError:
            # Another process rotated first; skip, the next write retries.
            return
