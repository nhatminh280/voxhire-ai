"""Allowed (session type, mode) pairs — the agreed flow (SOW-00 §2b)."""

import pytest

from app.common.enums import is_allowed_session_mode


@pytest.mark.parametrize(
    ("session_type", "mode"),
    [
        ("oa", "proctored"),
        ("screening", "ai_led"),
        ("screening", "human_led"),
        ("technical", "human_led"),
    ],
)
def test_allowed_pairs(session_type, mode):
    assert is_allowed_session_mode(session_type, mode)


@pytest.mark.parametrize(
    ("session_type", "mode"),
    [
        ("oa", "ai_led"),          # OA has no interviewer
        ("oa", "human_led"),
        ("technical", "ai_led"),   # technical is always human
        ("technical", "proctored"),
        ("screening", "proctored"),
        ("made_up", "ai_led"),
        ("screening", "made_up"),
    ],
)
def test_refused_pairs(session_type, mode):
    assert not is_allowed_session_mode(session_type, mode)
