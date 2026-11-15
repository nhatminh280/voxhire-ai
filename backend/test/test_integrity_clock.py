"""Browser times of an integrity event on the server clock (SOW-13 P7). No DB."""

import pytest

from app.services.integrity_service import _start_s, is_inventory, to_ms

NOW = 1_800_000_000.0  # server clock, epoch s


def test_browser_times_are_ms_and_older_clients_seconds_are_scaled():
    assert to_ms(NOW * 1000) == NOW * 1000
    assert to_ms(NOW) == NOW * 1000  # an older client's Date.now() / 1000
    assert to_ms(None) is None


def test_the_start_moves_by_the_skew_and_a_broken_clock_falls_back_to_now():
    skew_ms = 30_000.0  # the browser is 30 s behind
    assert _start_s(NOW * 1000 - 34_000, skew_ms, NOW) == pytest.approx(NOW - 4)
    assert _start_s(None, skew_ms, NOW) == NOW
    assert _start_s(NOW * 1000 + 3_600_000, 0.0, NOW) == NOW  # an hour in the future
    assert _start_s(1000.0, 0.0, NOW) == NOW  # 1970


def test_only_the_initial_inventory_is_context():
    assert is_inventory("device_change", "initial: 1 camera")
    assert not is_inventory("device_change", "added: microphone (AirPods)")
    assert not is_inventory("device_change", None)
    assert not is_inventory("key_shortcut", "initial: F12")
