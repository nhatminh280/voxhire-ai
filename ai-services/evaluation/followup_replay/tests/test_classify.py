import pytest

from evaluation.followup_replay import classify as C


@pytest.mark.parametrize("q", [
    "Bạn dựa vào đâu để chọn Redis làm giải pháp cache?",
    "Mười phút đó bạn chọn dựa trên tiêu chí nào?",
    "Tại sao bạn quyết định dùng Kafka ở đây?",
    "Điều gì khiến bạn chọn cách đó?",
    "Căn cứ nào để bạn đặt ngưỡng ba mươi?",
])
def test_template_frames_are_why_chose(q):
    assert C.follow_up_kind(q) == "why_chose"
    assert C.is_basis_template(q)


@pytest.mark.parametrize("q,kind", [
    ("Khi làm phần đó, bạn gặp khó khăn gì?", "difficulty"),
    ("Bạn có thể kể một ví dụ cụ thể không?", "example"),
    ("Bạn đã làm việc đó theo những bước nào?", "steps"),
    ("Phần bạn vừa nhắc hoạt động ra sao?", "how_it_works"),
    ("Sau khi làm xong, kết quả ra sao?", "result"),
    ("Trong nhóm ba người, bạn trực tiếp đảm nhận những phần việc nào?", "own_role"),
])
def test_other_kinds(q, kind):
    assert C.follow_up_kind(q) == kind
    assert not C.is_basis_template(q)


def test_unmatched_question_has_no_kind():
    assert C.follow_up_kind("Còn gì nữa không?") is None
    assert C.follow_up_kind("") is None
    assert C.follow_up_kind(None) is None


def test_kinds_are_the_v8_codes():
    from app.agents.interview_core.moves import FOLLOW_UP_KINDS
    for q in ("dựa vào đâu", "khó khăn", "ví dụ", "những bước", "hoạt động", "kết quả", "vai trò"):
        assert C.follow_up_kind(q) in FOLLOW_UP_KINDS


def test_leak_tokens_only_those_unseen():
    known = "Tụi mình dùng Zorbex với chỉ mục. Bộ Quibble. Làm hệ thống cho Alpha."
    # Zorbex was said; Kafka and RAG were not; Vietnamese words never count
    toks = C.leak_tokens("Bạn chọn Zorbex hay Kafka cho phần RAG?", known)
    assert toks == ["kafka", "rag"]


def test_leak_tokens_ignore_vietnamese_plain_words_and_short_ones():
    assert C.leak_tokens("Bạn làm sao cho nhanh trong ca đó?", "") == []
    assert C.leak_tokens("Bạn dùng gì?", "dùng") == []


def test_leak_tokens_case_insensitive_and_dedup():
    assert C.leak_tokens("Redis hoặc redis và REDIS?", "") == ["redis"]
    assert C.leak_tokens("Bạn dùng Redis?", "mình xài REDIS") == []
