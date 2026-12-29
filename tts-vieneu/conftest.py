"""Shared helpers for the tts-vieneu tests (no model, no network).

tts-vi has its own ``audio.py``/``app.py`` with the same module names, so the
modules here are always loaded under private names and ``sys.modules["audio"]``
is swapped only while ours is imported.
"""

import importlib.util
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent


def _load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, HERE / filename)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def vieneu_modules(monkeypatch):
    """Import tts-vieneu's ``audio`` and ``app`` without clashing with tts-vi."""
    previous = sys.modules.pop("audio", None)
    monkeypatch.syspath_prepend(str(HERE))
    try:
        audio = _load("audio", "audio.py")
        app = _load("tts_vieneu_app", "app.py")
        engine = _load("tts_vieneu_engine", "engine.py")
        yield audio, app, engine
    finally:
        sys.modules.pop("audio", None)
        sys.modules.pop("tts_vieneu_app", None)
        sys.modules.pop("tts_vieneu_engine", None)
        if previous is not None:
            sys.modules["audio"] = previous
