"""Keyword detection on the candidate's last words (R2, R3: skip request, "I don't know")."""

import pytest

from app.agents.interview_core.detect import admits_unknown, asks_to_skip


@pytest.mark.parametrize("said,want", [
    ("chuyển câu đi", True),
    ("Mình chuyển câu khác nhé ạ", True),
    ("em chuyển câu lệnh SQL cũ sang dùng ORM cho dễ đọc hơn", False),  # a real answer, 13 words
    ("khoan chuyển, cho em nghĩ", False),  # negated
    ("chưa chuyển đâu ạ", False),
    ("em dùng index", False),
    # chạy thật 07/11: STT nghe "chuyển câu" thành "kiển câu"
    ("Kiển câu đi", True),
    ("kiển câu", True),
    ("chiển câu đi ạ", True),
    ("chuyễn câu đi", True),
    ("em nghĩ kiển câu này thì phải dùng vector database để lưu embedding cho nhanh", False),  # câu dài
])
def test_asks_to_skip_short_only(said, want):
    assert asks_to_skip(said) is want


@pytest.mark.parametrize("said,want", [
    ("em không biết ạ", True),
    ("phần này em chưa tìm hiểu", True),
    ("dạ em chưa dùng bao giờ ạ", True),
    ("em không biết chính xác con số nhưng hệ thống chịu được khoảng 2000 request", False),  # an answer
    ("em dùng index", False),
    ("dạ em chưa làm cái này bao giờ", True),
    ("em không rõ phần này", True),
    # I1: refers to the question, hedges or carries content, or negates: left to the model
    ("em không rõ câu hỏi lắm", False),
    ("em không biết anh hỏi gì ạ", False),
    ("anh hỏi phần nào em không rõ?", False),
    ("em không biết hỏi về gì?", False),
    ("em không nhớ tên hàm nhưng dùng join", False),
    ("Em không biết nữa, chắc là index ạ", False),
    ("em không biết, có lẽ là cache", False),
    ("không phải em không biết đâu ạ", False),
    ("dạ không phải em chưa tìm hiểu", False),
])
def test_admits_unknown_short_only(said, want):
    assert admits_unknown(said) is want


# final review I2: an audio complaint is about hearing the question, not an admission
@pytest.mark.parametrize("said", ["em nghe không rõ ạ", "em nghe không rõ lắm", "em không nghe được câu hỏi",
                                  "em nghe chưa rõ ạ", "em nghe không kịp ạ", "em nghe không được ạ"])
def test_audio_complaint_is_not_an_admission(said):
    assert admits_unknown(said) is False
