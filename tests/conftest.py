"""Shared by the backend tests: `lock_session` refuses a db session with pending changes (config.STRICT_LOCKS), so a
caller that writes before it locks fails here instead of writing `sessions` before the case lock on Postgres."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from backend.app import config  # noqa: E402


@pytest.fixture(autouse=True)
def strict_locks(monkeypatch):
    monkeypatch.setattr(config, "STRICT_LOCKS", True, raising=False)


@pytest.fixture(autouse=True)
def risk_jobs(monkeypatch):
    """The risk brain's job (#33) starts in a thread at every commit that refreshed a report's integrity part; here it is
    only recorded (no thread hitting a fake bridge behind a test's back). A test that wants it calls sv.run_risk."""
    from backend.app import services as sv
    started: list[str] = []
    monkeypatch.setattr(sv, "start_risk", started.append)
    return started


@pytest.fixture(autouse=True)
def live_risk_pokes(monkeypatch):
    """The live HR alert (phases 1 and 3) asks the brain from a thread after each counted proctor event; here the pokes
    are only recorded. tests/test_risk_live.py drives the real throttle and run_live_risk itself."""
    from backend.app import services as sv
    poked: list[str] = []
    monkeypatch.setattr(sv, "poke_live_risk", poked.append)
    return poked


@pytest.fixture(autouse=True)
def code_review_jobs(monkeypatch):
    """The OA code review (#78) starts in a thread after each OA report written with AI assistance; here it is only
    recorded. tests/test_oa_code_review.py calls sv.run_code_review itself."""
    from backend.app import services as sv
    started: list[str] = []
    monkeypatch.setattr(sv, "start_code_review", started.append)
    return started
