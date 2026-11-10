"""Luật chống đổi nghĩa của lớp sửa lỗi ASR: hằng số nguyên văn từ thiết kế."""
from app.asr_fix.rules import MAX_WORDS, NEGATIONS, NUMBER_WORDS


def test_negation_list_is_verbatim():
    assert NEGATIONS == ("không", "chưa", "chẳng", "chả", "đâu", "đừng",
                         "không phải", "chưa từng", "không hề", "chưa bao giờ") and MAX_WORDS == 3


def test_number_words_cover_spoken_numbers():
    assert isinstance(NUMBER_WORDS, frozenset) and len(NUMBER_WORDS) == 24
    assert {"mười", "mươi", "trăm", "nghìn", "rưỡi", "lẻ"} <= NUMBER_WORDS
