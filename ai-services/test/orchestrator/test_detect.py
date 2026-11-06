"""Keyword detection on the candidate's last words (R2, R3: skip request, "I don't know")."""

import pytest

from app.agents.interview_core.detect import admits_unknown, asks_to_skip


@pytest.mark.parametrize("said,want", [
    ("chuyển câu đi", True),
    ("Mình chuyển câu khác nhé ạ", True),
    ("em chuyển câu lệnh SQL sang ORM cho dễ đọc hơn", False),  # a real answer, too long
    ("khoan chuyển, cho em nghĩ", False),  # negated
    ("chưa chuyển đâu ạ", False),
    ("em dùng index", False),
])
def test_asks_to_skip_short_only(said, want):
    assert asks_to_skip(said) is want


@pytest.mark.parametrize("said,want", [
    ("em không biết ạ", True),
    ("phần này em chưa tìm hiểu", True),
    ("dạ em chưa dùng bao giờ ạ", True),
    ("em không biết chính xác con số nhưng hệ thống chịu được khoảng 2000 request", False),  # an answer
    ("em dùng index", False),
])
def test_admits_unknown_short_only(said, want):
    assert admits_unknown(said) is want
