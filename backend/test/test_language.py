"""The session language helpers: exactly ``en`` / ``vi``, fixed by HR."""

import pytest

from app.common.language import normalize_language, parse_language


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("vi", "vi"), ("VI-vn", "vi"), ("vi_VN", "vi"), ("en", "en"),
     ("en-US", "en"), ("", "en"), (None, "en"), ("  vi ", "vi")],
)
def test_parse_language_accepts_en_and_vi_with_an_optional_region(raw, expected):
    assert parse_language(raw) == expected


@pytest.mark.parametrize("raw", ["fr", "vietnamese-ish", "e", "jp-JP"])
def test_parse_language_rejects_anything_else(raw):
    with pytest.raises(ValueError, match="interview_language"):
        parse_language(raw)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("vi", "vi"), ("vi-VN", "vi"), ("VI", "vi"), ("en", "en"), ("fr", "en"),
     ("", "en"), (None, "en")],
)
def test_normalize_language_maps_any_stored_value_onto_en_or_vi(raw, expected):
    assert normalize_language(raw) == expected
