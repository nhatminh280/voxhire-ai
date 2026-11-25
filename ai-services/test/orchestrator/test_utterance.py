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


def test_real_answer_containing_the_goodbye_phrase_is_kept():
    # chạy thật 07/11: cụm "chào và hẹn gặp lại" chỉ chiếm ít hơn 60% số chữ nên câu thật không bị lọc
    t = "dạ chào và hẹn gặp lại là câu em hay nói cuối buổi, còn câu này em dùng Redis để cache kết quả truy vấn"
    assert "chào và hẹn gặp lại" in t.lower()  # cụm nằm nguyên văn trong câu, bộ khớp thật sự chạy
    assert not is_hallucination(t)


@pytest.mark.parametrize("t", ["Chào và hẹn gặp lại!", "chào và hẹn gặp lại", "Hãy đăng ký kênh", "Nhớ đăng ký kênh nhé.", "Cảm ơn các bạn đã xem video",
                               "Hãy đăng ký kênh để không bỏ lỡ"])
def test_whisper_forms_are_caught(t):
    assert is_hallucination(t), t


@pytest.mark.parametrize("t", ["Nhấn đăng ký kênh của mình nhé", "Đăng ký kênh để ủng hộ kênh của mình nhé",
                               "Hãy đăng ký kênh để ủng hộ kênh của mình nhé", "Hãy like và subscribe kênh nhé",
                               "Các bạn nhớ like và subscribe nhé", "nhan dang ky kenh cua minh nhe"])
def test_dang_ky_kenh_family_is_caught(t):
    assert is_hallucination(t), t  # S8


@pytest.mark.parametrize("t", ["Em đăng ký kênh để học", "Mình đăng ký kênh Kafka để nhận message",
                               "Người dùng đăng ký kênh của mình trên hệ thống thông báo",
                               "Em có đăng ký khoá học online", "Em bật chuông thông báo cho ứng dụng"])
def test_real_answers_with_dang_ky_are_kept(t):
    assert not is_hallucination(t), t  # S8


def test_particles_alone_are_not_a_hallucination():
    for t in ("nhé", "Các bạn nhé", "ạ"):
        assert not is_hallucination(t), t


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


@pytest.mark.parametrize("t", ["Cảm ơn các bạn đã theo dõi và hẹn gặp lại.", "Amen", "amen.", "và các bài học tiếp theo",
                               "và bài hát", "Bài hát.", "bai hat", "Amen nhé"])
def test_trailing_and_short_inventions_are_caught(t):
    assert is_hallucination(t), t  # buổi f2032b32


@pytest.mark.parametrize("t", ["em hay nghe bài hát khi code", "amen là gì vậy",
                               "các bài học tiếp theo em sẽ học về Docker", "Sao mà đi bài này nhỉ?",
                               "em hay nghe bai hat khi code", "bài hát nào cũng được"])
def test_real_sentences_with_a_short_invention_inside_are_kept(t):
    assert not is_hallucination(t), t  # danh sách cả lượt chỉ khớp khi cả lượt bằng một mục


@pytest.mark.parametrize("t", ["Cảm ơn các bạn đã theo dõi và hẹn gặp lại.",
                               "cam on cac ban da theo doi va hen gap lai", "Và hẹn gặp lại các bạn"])
def test_and_see_you_again_is_caught(t):
    assert is_hallucination(t), t  # review T2


@pytest.mark.parametrize("t", ["Bao giờ hẹn gặp lại?", "khi nào hẹn gặp lại ạ", "hẹn gặp lại khách hàng",
                               "dạ hẹn gặp lại anh", "em sẽ demo và hẹn gặp lại khách hàng"])
def test_real_sentences_with_see_you_again_are_kept(t):
    assert not is_hallucination(t), t  # review T2: "hẹn gặp lại" trần quá rộng dưới ngưỡng 60%


@pytest.mark.parametrize("t", ["Các bạn xem phim này.", "thì xin chào tất cả các bạn", "Xin chào tất cả các bạn",
                               "Hẹn gặp lại các bạn trong những video tiếp theo.",
                               "Hẹn gặp lại trong những video tiếp theo nhé"])
def test_xin_chao_and_next_video_inventions_are_caught(t):
    assert is_hallucination(t), t  # F2, buổi 2faca128


@pytest.mark.parametrize("t", ["Dạ xin chào tất cả các bạn, em là Minh, em làm AI engineer",
                               "em hay xem phim này lúc rảnh", "em có làm mấy video tiếp theo về RAG cho team",
                               "em sẽ làm trong những video tiếp theo", "trong những video tiếp theo em sẽ thêm RAG",
                               "Xin chào", "Xem phim",
                               "Dự án chấp mục RAC của tôi là dự án culture người dùng thường là để build"])
def test_real_sentences_near_the_new_inventions_are_kept(t):
    assert not is_hallucination(t), t  # F2: câu thật chứa một phần cụm không bị chặn


def test_a_short_greeting_alone_is_dropped_by_the_long_phrase():
    # lời chào ngắn bị bỏ cũng không sao: giới hạn đã chấp nhận, "xin chào tất cả các bạn" đủ phủ 60%
    assert is_hallucination("Dạ xin chào tất cả các bạn")


def test_dang_ki_spelling_variant_is_hallucination():
    assert is_hallucination("Các bạn hãy đăng kí cho kênh lalaschool Để không bỏ lỡ những video hấp dẫn")


def test_dang_ky_cho_kenh_is_hallucination():
    assert is_hallucination("Hãy đăng ký cho kênh để không bỏ lỡ những video mới nhé")


def test_real_answer_with_dang_ki_is_kept():
    assert not is_hallucination("Em đăng kí tài khoản rồi lưu token vào Redis để kiểm tra phiên đăng nhập")


def test_hen_gap_lai_alone_is_a_hallucination():
    # offline end-to-end replay of m-ngan2: the quiet check delivered "Hẹn gặp lại." made from noise
    assert is_hallucination("Hẹn gặp lại.")
    assert not is_hallucination("Em hẹn gặp lại anh ở vòng sau ạ")
