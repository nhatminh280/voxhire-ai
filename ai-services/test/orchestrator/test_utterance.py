"""R1: the pure input gate (blocklist of STT hallucinations, filler-only detection)."""

import pytest

from app.orchestrator.utterance import is_hallucination, is_unclear


@pytest.mark.parametrize("t", [" Hãy subscribe cho kênh Ghiền Mì Gõ Để không bỏ lỡ những video hấp dẫn",
                               " Cảm ơn các bạn đã theo dõi.", "Hãy like và subscribe nhé",
                               "cam on cac ban da theo doi"])
def test_known_hallucinations_are_caught(t):
    assert is_hallucination(t)


def test_real_thanks_pass_blocklist():
    for t in ("Em cảm ơn anh", "cảm ơn bạn đã hỏi", "Cảm ơn", "Bạn có thể lặp lại câu hỏi cho tôi", ""):
        assert not is_hallucination(t), t


@pytest.mark.parametrize("t", [
    "Subscriber đăng ký kênh rồi nhận message qua Redis pub/sub",
    "Em đăng ký kênh YouTube để học",
    "cảm ơn các bạn đã xem xét hồ sơ của em",
    "Em đã nhớ đăng ký kênh rồi nhưng vẫn không thấy",
])
def test_real_answers_with_a_phrase_inside_are_kept(t):
    assert not is_hallucination(t), t  # I1: cụm khớp phải phủ >= 60% số chữ


@pytest.mark.parametrize("t", ["Hãy đăng ký kênh", "Nhớ đăng ký kênh nhé.", "Cảm ơn các bạn đã xem video",
                               "Hãy đăng ký kênh để không bỏ lỡ"])
def test_whisper_forms_are_caught(t):
    assert is_hallucination(t), t


@pytest.mark.parametrize("t", ["", "...", "ừm", "Ờ ờ", " K", "à, ừm."])
def test_fillers_are_unclear(t):
    assert is_unclear(t)


def test_short_real_answers_are_not_unclear():
    for t in ("Có", "Dạ", "Không", "Python", "Đâu", "Khám.", "Dạ không ạ"):
        assert not is_unclear(t), t


def test_interview_core_text_is_a_shim_of_text_vi():
    from app import text_vi
    from app.agents.interview_core import text

    assert text.contains_phrase is text_vi.contains_phrase
    assert text.fold is text_vi.fold and text.has_vietnamese_marks is text_vi.has_vietnamese_marks
