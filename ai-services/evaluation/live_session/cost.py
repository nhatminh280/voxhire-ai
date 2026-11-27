"""OpenRouter spend of a session: the difference of the key's ``usage`` before and after.

``GET https://openrouter.ai/api/v1/key`` returns ``{"data": {"usage": ..., "usage_daily": ..., "limit": ...,
"limit_remaining": ..., "label": ...}}``. The key is read here (env ``OPENROUTER_API_KEY`` or the repo's
``.env`` parsed, never sourced); it is never printed and the ``label`` is dropped. Only numeric fields leave
this module. The ``usage`` counter can lag a few seconds behind the calls, so ``usage_after`` waits and
re-reads until the value stops changing.
"""
from __future__ import annotations

import os
import pathlib
import time

import httpx

URL = "https://openrouter.ai/api/v1/key"
NUMERIC = ("usage", "usage_daily", "limit_remaining")
_ENV_FILE = pathlib.Path(__file__).resolve().parents[3] / ".env"


def _api_key() -> str:
    key = os.environ.get("OPENROUTER_API_KEY", "")
    if key:
        return key
    try:
        for line in _ENV_FILE.read_text().splitlines():
            name, sep, value = line.partition("=")
            if sep and name.strip() == "OPENROUTER_API_KEY":
                return value.strip().strip("'\"")
    except OSError:
        pass
    return ""


def read_usage(client: httpx.Client | None = None) -> dict[str, float]:
    """The numeric usage fields of the key; ``{}`` when the key or the endpoint is not available."""
    key = _api_key()
    if not key:
        return {}
    own = client is None
    client = client or httpx.Client(timeout=20)
    try:
        r = client.get(URL, headers={"Authorization": f"Bearer {key}"})
        r.raise_for_status()
        data = (r.json() or {}).get("data") or {}
        return {k: float(data[k]) for k in NUMERIC if isinstance(data.get(k), (int, float))}
    except Exception:  # noqa: BLE001 - cost is a side metric: a failed read must not stop a run
        return {}
    finally:
        if own:
            client.close()


def usage_after(before: dict[str, float], *, settle_s: float = 6.0, tries: int = 4) -> dict[str, float]:
    """Re-read until ``usage`` stops moving (the counter lags the calls)."""
    last: dict[str, float] = {}
    for _ in range(tries):
        time.sleep(settle_s)
        now = read_usage()
        if now and last and now.get("usage") == last.get("usage"):
            return now
        last = now or last
    return last


def delta_usd(before: dict[str, float], after: dict[str, float]) -> float | None:
    """Spend between two reads, USD; None when either read failed."""
    if "usage" not in before or "usage" not in after:
        return None
    return round(after["usage"] - before["usage"], 6)
