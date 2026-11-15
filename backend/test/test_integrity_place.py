"""Placing an integrity event on the candidate's video (SOW-13 P12)."""

from app.services.integrity_service import LEAD_S, place

PARTS = [
    {"id": "a", "kind": "video", "started_at": 1000.0, "ended_at": 1600.0},
    {"id": "mic", "kind": "audio", "started_at": 1000.0, "ended_at": 2000.0},
    {"id": "b", "kind": "video", "started_at": 1700.0, "ended_at": None},  # after a rejoin
]


def test_the_jump_opens_a_few_seconds_before_the_moment():
    assert place(1100.0, PARTS) == ("a", 100.0 - LEAD_S)


def test_an_early_moment_seeks_to_the_start():
    assert place(1002.0, PARTS) == ("a", 0.0)


def test_after_a_rejoin_the_new_part_is_used_and_audio_never():
    assert place(1800.0, PARTS) == ("b", 100.0 - LEAD_S)


def test_a_moment_between_parts_or_before_any_is_not_recorded():
    assert place(1650.0, PARTS) == (None, None)
    assert place(900.0, PARTS) == (None, None)
