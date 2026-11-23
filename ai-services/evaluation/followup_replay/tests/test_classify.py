import pytest

from evaluation.followup_replay import classify as C


@pytest.mark.parametrize("q", [
    "Bạn dựa vào đâu để chọn Redis làm giải pháp cache?",
    "Mười phút đó bạn chọn dựa trên tiêu chí nào?",
    "Căn cứ nào để bạn đặt ngưỡng ba mươi?",
    "Bạn dựa trên cơ sở nào để chọn cách đó?",
    "Bạn dựa trên điều gì để quyết định dùng Kafka?",
])
def test_template_frames_are_why_chose(q):
    assert C.follow_up_kind(q) == "why_chose"
    assert C.is_basis_template(q)


@pytest.mark.parametrize("q", [
    "Tại sao bạn quyết định dùng Kafka ở đây?",
    "Điều gì khiến bạn chọn cách đó?",
    "Vì sao bạn dùng Redis cho việc lưu phiên đăng nhập?",
])
def test_plain_why_is_why_chose_not_the_template(q):
    assert C.follow_up_kind(q) == "why_chose"
    assert not C.is_basis_template(q)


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


def test_prompt_examples_are_the_seven_quoted_questions_of_v8():
    ex = C.prompt_examples()
    assert len(ex) == 7
    assert "Vì sao bạn dùng X cho việc này?" in ex and "Trong X, phần bạn tự làm là gì?" in ex


def test_is_verbatim_example_ignores_case_and_punctuation_and_x_is_any_short_detail():
    ex = C.prompt_examples()
    assert C.is_verbatim_example("vì sao bạn dùng Zorbex cho việc này ?", ex)  # the example's frame around the focus
    assert C.is_verbatim_example("  Sau khi làm chỉ mục Quibble, kết quả ra sao?  ", ex)
    assert not C.is_verbatim_example("Vì sao bạn dùng cho việc này?", ex)  # X is at least one word
    assert not C.is_verbatim_example("Vì sao bạn chọn Zorbex thay vì Quibble?", ex)
    assert not C.is_verbatim_example("Khi làm " + "chữ " * 12 + ", phần nào khó nhất?", ex)  # X is short
    assert not C.is_verbatim_example("", ex)
    assert C.is_verbatim_example("Vì sao bạn dùng cái đó cho việc này?", ["Vì sao bạn dùng cái đó cho việc này?"])


@pytest.mark.parametrize("question", [
    "Bạn có thể nói rõ hơn về Zorbex không?", "Bạn có thể kể thêm một lần như vậy không ạ?",
    "Bạn chia sẻ thêm về chỉ mục được không?", "Phần đó bạn giải thích lại được không nhỉ?",
])
def test_disguised_yes_no_is_flagged(question):
    assert C.is_disguised_yes_no(question)


@pytest.mark.parametrize("question", [
    "Bạn đo thời gian đó như thế nào?", "Bạn có dùng cache cho Zorbex không?",  # a plain "có … không" is allowed
    "Phần nào không chạy được?", "Vì sao bạn có thể bỏ qua bước đó?", "", None,
])
def test_direct_questions_are_not_disguised_yes_no(question):
    assert not C.is_disguised_yes_no(question)


def _words_file(tmp_path, monkeypatch):
    words = tmp_path / "vi_words.txt"
    words.write_text("truy vấn\nchậm dần\nkiểm tra\nkế hoạch\nthực thi\ndữ liệu\nthêm vào\n", encoding="utf-8")
    monkeypatch.setattr(C, "VI_WORDS_PATH", words)


def test_readable_needs_six_words_mostly_known_syllables_or_latin(tmp_path, monkeypatch):
    _words_file(tmp_path, monkeypatch)
    assert C.readable("Truy vấn chậm dần, kiểm tra kế hoạch thực thi.")       # 8 known syllables
    assert C.readable("Truy vấn chậm dần thì thêm index vào Postgres.")       # Latin counts; "thì" unknown: 8/9
    assert not C.readable("Truy vấn chậm dần thì xoà kiểm.")                  # 5/7 = 71%
    assert not C.readable("Kiểm tra kế hoạch thực.")                          # five words
    assert C.readable("Kiểm tra 3 lần kế hoạch thực thi dữ liệu.")            # digits ignored, "lần" unknown: 7/8
    monkeypatch.setattr(C, "VI_WORDS_PATH", tmp_path / "missing.txt")
    assert not C.readable("Truy vấn chậm dần, kiểm tra kế hoạch thực thi.")  # no list: nothing Vietnamese is known


def test_focus_grounding_counts_focus_words_found_in_the_answer():
    assert C.focus_grounding("chỉ mục Quibble", "Tụi mình dùng Zorbex với chỉ mục quibble.") == (3, 3)
    assert C.focus_grounding("chia nhỏ văn bản", "Tụi mình dùng Zorbex.") == (0, 4)
    assert C.focus_grounding("", "x") == (0, 0) and C.focus_grounding(None, "x") == (0, 0)


def test_leak_tokens_skip_lowercase_vietnamese_syllables_from_the_word_list(tmp_path, monkeypatch):
    words = tmp_path / "vi_words.txt"
    words.write_text("theo dõi\nchia sẻ\ntruy vấn\n", encoding="utf-8")
    monkeypatch.setattr(C, "VI_WORDS_PATH", words)
    assert C.leak_tokens("Bạn theo dõi, chia nhỏ và truy vấn Kafka thế nào?", "") == ["kafka"]
    assert C.leak_tokens("Bạn dùng Truy hay TRUY?", "") == ["truy"]  # only lower-case tokens are skipped
    monkeypatch.setattr(C, "VI_WORDS_PATH", tmp_path / "missing.txt")  # no list: only the built-in plain words
    assert C.leak_tokens("Bạn theo dõi nó thế nào?", "") == ["theo"]
