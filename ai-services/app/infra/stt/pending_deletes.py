"""AssemblyAI transcript ids the worker created and could not delete yet, kept in a local file until a later session's
sweep deletes them (the spec: AssemblyAI's copy must not stay once the text is read).

One JSON line per id, ``{"id": "<transcript id>"}``, nothing else. Several worker processes share the file: every read
or write holds an exclusive ``fcntl.flock`` on it, only for the file operation, never across a network call. A sweep
``claim``s the ids (reads them and takes them out in one locked step), deletes them, then ``add``s back the ones still
there; so two sweeps never hold the same id and a worker appending at its shutdown waits milliseconds, not a sweep.
Only ids matching ``TRANSCRIPT_ID`` are written or read back. Blocking calls (the lock is polled up to ``lock_wait_s``):
run them in a thread.
"""
import fcntl
import json
import os
import re
import time
from collections.abc import Iterable
from pathlib import Path
from typing import IO

TRANSCRIPT_ID = re.compile(r"^[A-Za-z0-9_-]{1,128}$")  # what goes into the DELETE path, nothing else
LOCK_WAIT_S = 1.0  # a lock held longer than this (a stuck process) fails the call: ``TimeoutError``
MAX_CLAIM = 200  # ids one sweep takes; the rest stay for the next one
_LOCK_POLL_S = 0.01


def _lines(ids: Iterable[str]) -> str:
    return "".join(json.dumps({"id": i}) + "\n" for i in ids)


def _parse(text: str) -> list[str]:
    """The valid ids of the file, in order, once each; any other line (broken, foreign) is dropped, never deleted."""
    out: dict[str, None] = {}
    for line in text.splitlines():
        try:
            tid = json.loads(line).get("id")
        except (ValueError, AttributeError):
            continue
        if isinstance(tid, str) and TRANSCRIPT_ID.match(tid):
            out[tid] = None
    return list(out)


class PendingDeletes:
    """The pending-delete file at ``path`` (its folder is created on the first ``add``)."""

    def __init__(self, path: str | Path, *, lock_wait_s: float = LOCK_WAIT_S) -> None:
        self.path = Path(path)
        self._lock_wait_s = lock_wait_s

    def add(self, ids: Iterable[str]) -> int:
        """Append ``ids`` (valid ones, once each); the number written."""
        new = [i for i in dict.fromkeys(ids) if isinstance(i, str) and TRANSCRIPT_ID.match(i)]
        if not new:
            return 0
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as fh:
            self._lock(fh)
            fh.write(_lines(new))
            fh.flush()
            os.fsync(fh.fileno())
        return len(new)

    def claim(self, limit: int = MAX_CLAIM) -> list[str]:
        """Take up to ``limit`` ids out of the file (the rest stay); the caller adds back the ones it could not delete.
        No file: nothing (it is not created)."""
        try:
            fd = os.open(self.path, os.O_RDWR)
        except FileNotFoundError:
            return []
        with os.fdopen(fd, "r+", encoding="utf-8") as fh:
            self._lock(fh)
            ids = _parse(fh.read())
            taken, rest = ids[:limit], ids[limit:]
            fh.seek(0)
            fh.truncate()
            fh.write(_lines(rest))
            fh.flush()
            os.fsync(fh.fileno())
        return taken

    def _lock(self, fh: IO) -> None:
        """An exclusive lock on the open file (released when it closes), polled up to ``lock_wait_s``."""
        deadline = time.monotonic() + self._lock_wait_s
        while True:
            try:
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                return
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise TimeoutError("pending-delete file locked") from None
                time.sleep(_LOCK_POLL_S)
