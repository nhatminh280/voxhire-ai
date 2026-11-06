"""Static guard: the ClickHouse logging helpers are keyword-only.

``_ch_system_event`` / ``_ch_testcase`` take ``**kwargs`` only, so a
positional call raises TypeError at runtime — and because the helpers are
called after the request's real work, that surfaces as a 500 on an
otherwise-successful route (the HR observer join, first real deployment).
No DB needed: this scans the source tree.
"""

import ast
from pathlib import Path

_APP = Path(__file__).resolve().parents[1] / "app"
_KEYWORD_ONLY = {"_ch_system_event", "_ch_testcase"}


def _positional_calls() -> list[str]:
    hits = []
    for path in sorted(_APP.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id in _KEYWORD_ONLY
                and node.args
            ):
                hits.append(f"{path.relative_to(_APP)}:{node.lineno}")
    return hits


def test_logging_helpers_are_never_called_positionally():
    assert _positional_calls() == []
