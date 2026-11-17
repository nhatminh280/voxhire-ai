"""Layout guards for the phase-based source refactor (pure moves).

Four checks that catch a broken import path, logger name or Docker entry
command after modules are moved:

* every module under ``app/`` still imports;
* every ``import app.X`` / ``from app.X import name`` anywhere under
  ``ai-services/`` still resolves;
* every logger name recorded at the baseline still exists;
* the two Docker entry modules keep their ``main`` / CLI wiring.

Baselines (``logger_names.txt``, ``known_failures.txt``) are regenerated with::

    .venv/bin/python -m test.layout.test_layout_guards --write-baseline

Later tasks may only *remove* lines from them.
"""
from __future__ import annotations

import ast
import importlib
import logging
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent  # ai-services/
APP = ROOT / "app"
LOGGER_FILE = HERE / "logger_names.txt"
KNOWN_FILE = HERE / "known_failures.txt"

_SKIP_DIRS = {".venv", "__pycache__", "node_modules", "site-packages"}


# ---------------------------------------------------------------- helpers
def _read_lines(path: Path) -> list[str]:
    return path.read_text(encoding="utf-8").splitlines() if path.exists() else []


def _known_failures() -> set[str]:
    """Statements (``import x`` / ``from x import y``) known broken at baseline."""
    out = set()
    for line in _read_lines(KNOWN_FILE):
        stmt = line.split("#", 1)[0].strip()
        if stmt:
            out.add(stmt)
    return out


def _app_modules() -> list[str]:
    """Dotted names of every module under app/, except app/test and caches."""
    names = []
    for py in sorted(APP.rglob("*.py")):
        rel = py.relative_to(ROOT)
        if "__pycache__" in rel.parts or rel.parts[:2] == ("app", "test"):
            continue
        parts = list(rel.with_suffix("").parts)
        if parts[-1] == "__init__":
            parts.pop()
        names.append(".".join(parts))
    return names


def _try_import(name: str) -> str | None:
    """Import ``name``; return None on success, else a short error text."""
    try:
        importlib.import_module(name)
    except BaseException as exc:  # noqa: BLE001 - SystemExit etc. count too
        if isinstance(exc, KeyboardInterrupt):
            raise
        return f"{type(exc).__name__}: {exc}"
    return None


def _all_py_files() -> list[Path]:
    return sorted(
        p for p in ROOT.rglob("*.py") if not _SKIP_DIRS & set(p.relative_to(ROOT).parts)
    )


def _is_app(mod: str | None) -> bool:
    return mod == "app" or (mod or "").startswith("app.")


def _app_imports(path: Path):
    """Yield (lineno, statement) for each absolute app import in a file.

    Statements are per name: ``import app.x`` or ``from app.x import name``.
    Covers imports inside functions and ``if TYPE_CHECKING`` blocks.
    """
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    except SyntaxError:
        return
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if _is_app(alias.name):
                    yield node.lineno, f"import {alias.name}"
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and _is_app(node.module):
            for alias in node.names:
                if alias.name != "*":
                    yield node.lineno, f"from {node.module} import {alias.name}"


def _statement_error(stmt: str, cache: dict[str, str | None]) -> str | None:
    """Return why an import statement does not resolve (None when it does)."""
    words = stmt.split()
    mod = words[1]
    if mod not in cache:
        cache[mod] = _try_import(mod)
    if cache[mod]:
        return cache[mod]
    if words[0] == "from":
        name = words[3]
        if hasattr(sys.modules[mod], name):
            return None
        sub = f"{mod}.{name}"
        if sub not in cache:
            cache[sub] = _try_import(sub)
        return None if cache[sub] is None else f"no name {name!r} in {mod}"
    return None


def _resolve_failures() -> list[tuple[str, str, str]]:
    """All broken app imports as (file, statement, error), file:line included."""
    cache: dict[str, str | None] = {}
    bad = []
    for path in _all_py_files():
        rel = path.relative_to(ROOT).as_posix()
        for lineno, stmt in _app_imports(path):
            err = _statement_error(stmt, cache)
            if err:
                bad.append((f"{rel}:{lineno}", stmt, err))
    return bad


def _module_failures() -> list[tuple[str, str, str]]:
    """Modules under app/ that fail to import as (file, statement, error)."""
    bad = []
    for name in _app_modules():
        err = _try_import(name)
        if err:
            bad.append((name.replace(".", "/") + ".py", f"import {name}", err))
    return bad


def _logger_names() -> list[str]:
    for name in _app_modules():
        _try_import(name)
    return sorted(
        n
        for n, lg in logging.root.manager.loggerDict.items()
        if n.startswith("app.") and isinstance(lg, logging.Logger)
    )


# ------------------------------------------------------------------ tests
def test_every_app_module_imports():
    known = _known_failures()
    bad = [f"{f}  {s}  ({e})" for f, s, e in _module_failures() if s not in known]
    assert not bad, "app modules failed to import:\n" + "\n".join(bad)


def test_every_app_import_resolves():
    known = _known_failures()
    bad = [f"{f} {s}  ({e})" for f, s, e in _resolve_failures() if s not in known]
    assert not bad, "app imports no longer resolve:\n" + "\n".join(bad)


def test_logger_names_kept():
    expected = {n for n in _read_lines(LOGGER_FILE) if n.strip()}
    missing = sorted(expected - set(_logger_names()))
    assert not missing, "logger names missing after import:\n" + "\n".join(missing)


def test_entry_modules_keep_their_main():
    serve = importlib.import_module("app.orchestrator.serve")
    assert callable(serve.main)
    serve_src = Path(serve.__file__).read_text(encoding="utf-8")
    assert 'if __name__ == "__main__":' in serve_src

    agent_src = (APP / "agents" / "interview" / "agent.py").read_text(encoding="utf-8")
    for needle in (
        "cli.run_app(",
        "WorkerOptions(",
        "request_fnc=accept_job",
        "entrypoint_fnc=entrypoint",
    ):
        assert needle in agent_src, f"agent.py lost {needle!r}"


def test_fsm_observe_is_the_function():
    """``fsm.observe`` is the public predicate, not a submodule of the same name."""
    import inspect

    import app.orchestrator.fsm as fsm

    assert inspect.isfunction(fsm.observe)


# --------------------------------------------------------- baseline writer
def write_baseline() -> None:
    """Regenerate both baseline files from the current tree."""
    known = {}  # statement -> set of files
    for file, stmt, _err in _module_failures() + _resolve_failures():
        known.setdefault(stmt, set()).add(file.split(":", 1)[0])
    lines = [f"{s}  # {f}" for s in sorted(known) for f in sorted(known[s])]
    KNOWN_FILE.write_text("".join(f"{x}\n" for x in lines), encoding="utf-8")
    LOGGER_FILE.write_text("".join(f"{n}\n" for n in _logger_names()), encoding="utf-8")
    print(f"known_failures: {len(lines)} lines; logger_names: {len(_logger_names())}")


if __name__ == "__main__":
    if "--write-baseline" in sys.argv:
        write_baseline()
    else:
        sys.exit("usage: python -m test.layout.test_layout_guards --write-baseline")
