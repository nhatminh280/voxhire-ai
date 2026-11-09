"""cost.py arithmetic, S10 window start, and that nothing here prints or stores a key."""
import pathlib
import re

from evaluation.live_session import cost, scoring
from evaluation.live_session.scenarios import SCENARIOS

HERE = pathlib.Path(__file__).resolve().parents[1]


def test_cost_delta_is_a_difference_of_usage():
    assert cost.delta_usd({"usage": 1.25}, {"usage": 1.5}) == 0.25
    assert cost.delta_usd({}, {"usage": 1.5}) is None


def test_cost_without_key_returns_nothing(monkeypatch):
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.setattr(cost, "_ENV_FILE", HERE / "does-not-exist.env")
    assert cost.read_usage() == {}


def test_s10_window_starts_at_its_first_fragment():
    tl = [{"t": "2026-11-09T20:00:00.000Z", "ev": "scn_start", "scn": "S10"},
          {"t": "2026-11-09T20:01:00.000Z", "ev": "clip_start", "clip": "s10a"},
          {"t": "2026-11-09T20:02:00.000Z", "ev": "scn_end", "scn": "S10"}]
    t0, t1 = scoring.windows(tl)["S10"]
    from evaluation.live_session import metrics as M
    assert abs(t0 - (M.iso_to_epoch("2026-11-09T20:01:00Z") - 0.5)) < 1e-6
    assert abs(t1 - (M.iso_to_epoch("2026-11-09T20:02:00Z") + scoring.TAIL_S)) < 1e-6


def test_no_secret_is_printed_or_written_by_the_suite_code():
    for path in HERE.glob("*.py"):
        text = path.read_text()
        assert not re.search(r"print\([^)]*(api_key|_api_key\(\)|Authorization)", text), path.name
        assert "sk-or-" not in text


def test_every_scenario_has_steps_and_a_session():
    assert all(s.steps and s.session in ("A", "B") for s in SCENARIOS)
