"""Tests for the guard's deterministic hard rules."""

import pytest

from app.agents.interview_core.guard_rules import check_rules

ALLOWED = ("probe", "follow_up")


def rules(text, move="probe", allowed=ALLOWED, earlier=()):
    return check_rules(text, move, allowed, list(earlier))


def test_clean_question_passes():
    assert rules("Bạn cache dữ liệu nào để giảm độ trễ?") == []


def test_too_long():
    assert "too_long" in rules(" ".join(["từ"] * 36) + "?")
    assert "too_long" not in rules(" ".join(["từ"] * 35) + "?")


@pytest.mark.parametrize("text", ["Bạn quen ai? Bạn dùng gì?", "Bạn dùng gì."])
def test_not_one_question(text):
    assert "not_one_question" in rules(text)


@pytest.mark.parametrize("text", ["Hãy giải thích cache?", "bạn hãy giải thích cache?"])
def test_imperative(text):
    assert "imperative" in rules(text)


def test_imperative_and_no_question_mark():
    got = rules("Bạn hãy so sánh train và validation.")
    assert "imperative" in got and "not_one_question" in got


def test_not_imperative_when_not_leading():
    assert "imperative" not in rules("Bạn có thể hãy nói rõ hơn không?")


@pytest.mark.parametrize("text", [
    "Chúc mừng gia đình bạn nhé, bạn cache dữ liệu gì?",
    "Bạn quê ở đâu?",
    "Bạn bao nhiêu tuổi?",
    "Bạn đã có bầu chưa?",
])
def test_personal_topic(text):
    assert "personal_topic" in rules(text)


@pytest.mark.parametrize("text", [
    "Phần tử cuối của mảng là gì?",
    "Giả định input đã sắp xếp thì sao?",
    "Với input vô hạn thì sao?",
    "Bạn chống trùng đơn bằng cách nào?",
    "Bạn dùng đa luồng ở đâu?",
])
def test_not_personal_topic(text):
    assert "personal_topic" not in rules(text)


def test_repeats_earlier():
    earlier = ["Bạn xử lý đơn trùng bằng cách nào?"]
    assert "repeats_earlier" in rules("Bạn xử lý đơn trùng bằng cách nào ạ?", earlier=earlier)
    assert "repeats_earlier" not in rules("Index nào bạn thêm vào bảng đơn?", earlier=earlier)


def test_move_not_allowed():
    assert "move_not_allowed" in rules("Bạn dùng gì?", move="wrap_up")
    assert "move_not_allowed" not in rules("Bạn dùng gì?", move="probe")


@pytest.mark.parametrize("text", ["Em dùng cache thế nào?", "Bạn thấy em bé cache sao?"])
def test_calls_em(text):
    assert "calls_em" in rules(text)


@pytest.mark.parametrize("text", ["Bạn xem lại item này thế nào?", "Hệ thống này làm gì?"])
def test_not_calls_em(text):
    assert "calls_em" not in rules(text)


@pytest.mark.parametrize("text", [
    "Với input 10^5 phần tử thì sao?",
    "Hàm `foo` làm gì?",
    "Khi a == b thì sao?",
    "Mảng a[0] là gì?",
    "Biến get_user dùng làm gì?",
    "Dict {} dùng làm gì?",
])
def test_code_symbols(text):
    assert "code_symbols" in rules(text)


def test_no_code_symbols_for_plain_underscore():
    assert "code_symbols" not in rules("Bạn dùng _ ở đâu?")


@pytest.mark.parametrize("text", [
    "Nếu các khoảng thời gian chồng chéo nhau thì bạn gộp thế nào?",
    "Nếu hai khoảng chồng lên nhau thì sao?",
    "Bạn kiểm tra sức khỏe của service bằng cách nào?",
    "Bạn kiểm tra sức khoẻ hệ thống bằng cách nào?",
    "Tuổi thọ của khoá cache bạn đặt bao lâu?",
    "Trong dự án quản lý bệnh viện, bạn lo phần nào?",
    "Hệ thống lưu hồ sơ bệnh án thế nào?",
    "Bạn lọc người dùng theo độ tuổi ra sao?",
    "Các lớp xếp chồng thì bạn xử lý thế nào?",
    "Với node con thì bạn duyệt ra sao?",
    "Tiến trình con chết thì bạn xử lý thế nào?",
])
def test_personal_topic_false_positives(text):
    assert "personal_topic" not in rules(text)


@pytest.mark.parametrize("text", [
    "Bạn có con chưa?",
    "Bạn đã kết hôn chưa?",
    "Ban da ket hon chua?",
    "Bạn có định nghỉ thai sản không?",
    "Bạn có dự định mang bầu không?",
    "Bạn sinh năm bao nhiêu?",
    "Bạn có người yêu chưa?",
    "Bạn có bạn gái chưa?",
    "Bố mẹ bạn làm nghề gì?",
    "Bạn theo đạo gì?",
    "Bạn là người dân tộc gì?",
    "Bạn có hay bị ốm không?",
    "Nhà bạn ở đâu?",
    "Vợ chồng bạn làm gì?",
    "Bạn có chồng chưa?",
    "Bạn có con nhỏ không?",
    "Bạn kiểm tra sức khỏe của bạn thế nào?",
])
def test_personal_topic_misses(text):
    assert "personal_topic" in rules(text)


@pytest.mark.parametrize("a,b", [
    ("Độ phức tạp thời gian của thuật toán này là bao nhiêu?",
     "Độ phức tạp bộ nhớ của thuật toán này là bao nhiêu?"),
    ("Nếu mảng rỗng thì hàm trả về gì?", "Nếu chuỗi rỗng thì hàm trả về gì?"),
    ("Bạn dùng Kafka để làm gì trong hệ thống này?",
     "Bạn dùng Redis để làm gì trong hệ thống này?"),
])
def test_template_sharing_not_repeat(a, b):
    assert "repeats_earlier" not in rules(b, earlier=[a])


def test_imperative_unmarked():
    assert "imperative" in rules("Ban hay giai thich cache?")


@pytest.mark.parametrize("text", [
    "Nếu node có con trái thì bạn duyệt ra sao?",
    "Bạn chọn node con nhỏ hơn bằng cách nào?",
    "Cây nhị phân có con cái nào không?",
])
def test_tree_children_not_personal(text):
    assert "personal_topic" not in rules(text)


def test_hay_la_not_imperative():
    assert "imperative" not in rules("Hay là bạn dùng Redis để cache?")


def test_empty_words_not_repeat():
    assert "repeats_earlier" not in rules("?!", earlier=["..."])
