"""In-memory failed-login limiter. One process, so a dict of timestamps is enough; a restart clears it."""
import threading
import time
from collections import deque


class LoginLimiter:
    """Blocks a key after `max_fails` failures within `window_s` seconds."""

    def __init__(self, max_fails: int = 5, window_s: float = 900, clock=time.monotonic):
        self.max_fails = max_fails
        self.window_s = window_s
        self._clock = clock
        self._hits: dict[str, deque] = {}
        self._lock = threading.Lock()

    def _live(self, key: str, now: float):
        q = self._hits.get(key)
        if q is None:
            return None
        while q and now - q[0] > self.window_s:
            q.popleft()
        if not q:  # drop empty keys so scanning IPs cannot grow the dict forever
            del self._hits[key]
            return None
        return q

    def blocked(self, *keys: str) -> bool:
        now = self._clock()
        with self._lock:
            return any(len(q := self._live(k, now) or ()) >= self.max_fails for k in keys)

    def fail(self, *keys: str) -> None:
        now = self._clock()
        with self._lock:
            for k in keys:
                self._live(k, now)
                self._hits.setdefault(k, deque()).append(now)

    def reset(self, *keys: str) -> None:
        with self._lock:
            for k in keys:
                self._hits.pop(k, None)

    def clear(self) -> None:
        with self._lock:
            self._hits.clear()


LOGIN = LoginLimiter()
