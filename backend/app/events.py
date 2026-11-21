"""In-process pub/sub for SSE (one HR account → one global stream)."""
import asyncio
import json

_subscribers: set[asyncio.Queue] = set()
_loop: asyncio.AbstractEventLoop | None = None


def bind_loop(loop):
    global _loop
    _loop = loop


def publish(kind: str, **data):
    """Thread-safe: callable from worker threads."""
    msg = json.dumps({"type": kind, **data})
    if _loop is None:
        return
    for q in list(_subscribers):
        _loop.call_soon_threadsafe(q.put_nowait, msg)


def subscribe() -> asyncio.Queue:
    q: asyncio.Queue = asyncio.Queue()
    _subscribers.add(q)
    return q


def unsubscribe(q):
    _subscribers.discard(q)
