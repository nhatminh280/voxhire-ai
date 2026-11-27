"""Make JSON safe for a Postgres ``jsonb`` column (final review C1).

``jsonb`` refuses the NUL character (``\\u0000``) and a lone UTF-16 surrogate, though both are valid in a Python ``str``
and in JSON text. One of them in a JD or HR notes extracted from a PDF, a candidate's code or a transcript line would
make the write fail on every retry, and the session would wait for it forever. Every ``jsonb`` write of the v2 path
(grading evidence, webhook bodies, stored replies) goes through ``jsonb_dumps``, which drops them from every key and
string value; a surrogate pair becomes its one character. Nothing else is changed.
"""

from __future__ import annotations

import json
import re
from typing import Any

_UNSAFE = re.compile("[\x00\ud800-\udfff]")


def jsonb_safe(value: Any) -> Any:
    """``value`` (plain JSON data) with NUL and lone surrogates dropped from its strings; a clean string is kept as is."""
    if isinstance(value, str):
        if _UNSAFE.search(value) is None:
            return value
        # a pair joins into its character, a lone surrogate is dropped
        value = value.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "ignore")
        return value.replace("\x00", "")
    if isinstance(value, dict):
        return {jsonb_safe(k): jsonb_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [jsonb_safe(v) for v in value]
    return value


def jsonb_dumps(value: Any) -> str:
    """``json.dumps`` of ``jsonb_safe(value)``: text a ``%s::jsonb`` parameter always takes."""
    return json.dumps(jsonb_safe(value))
