"""Luật chống đổi nghĩa, định vị chữ gốc và danh sách từ tiếng Việt (tải lúc build, không commit)."""
import pytest

from app.asr_fix import guard
from app.asr_fix.guard import WORDS_PATH, is_vi_word, locate, violation, vi_words_available

LICENSE_PATH = WORDS_PATH.with_name("LICENSE-vi_words.txt")


@pytest.fixture(autouse=True)
def _fresh_word_cache():
    """`_load` nạp một lần; test nào đổi WORDS_PATH không được để lại cache cho test sau."""
    guard._load.cache_clear()
    yield
    guard._load.cache_clear()


@pytest.mark.parametrize("orig,rep,code", [
    ("bản đồ", "pandas", None), ("không dùng", "Kafka", "negation"), ("ây pi", "không API", "negation"),
    ("khong", "Kafka", "negation"), ("mười phút", "Redis", "number"), ("3 lần", "Redis", "number"),
    ("một hai ba bốn", "Kafka", "too_many_words"), ("Redis", "Redis", "same"), ("", "Redis", "empty")])
def test_violation_codes(orig, rep, code):
    assert violation(orig, rep) == code


def test_violation_empty_either_side_and_same_after_nfc():
    assert violation("Redis", "  ") == "empty"
    assert violation("r\u00ea \u0111\u00edt", "re\u0302 \u0111i\u0301t") == "same"  # NFC và NFD của cùng một chuỗi


@pytest.mark.skipif(not WORDS_PATH.exists(), reason="vi_words.txt chưa tải (scripts/fetch_vi_words.py)")
def test_kit_trap_words_are_vietnamese():
    assert all(is_vi_word(w) for w in ("bản đồ", "cà phê", "đốc công"))
    assert not is_vi_word("phát a pi") and not is_vi_word("lăng chên")


def test_locate_requires_one_whole_word_match():
    assert locate("Em dùng Rê đít.", "rê đít") == (8, 14)
    assert locate("rê đít và rê đít", "rê đít") is None and locate("em dùng rê đít", "rê đ") is None


def test_locate_empty_original_and_overlap_are_none():
    assert locate("em dùng", "") is None
    assert locate("a a a", "a a") is None  # hai vị trí chồng nhau


@pytest.mark.skipif(not WORDS_PATH.exists(), reason="vi_words.txt chưa tải (scripts/fetch_vi_words.py)")
def test_word_list_shape_and_license():
    lines = WORDS_PATH.read_text(encoding="utf-8").splitlines()
    assert 5_000 <= len(lines) <= 200_000 and all(2 <= len(w.split()) <= 4 and w == w.lower() for w in lines)
    lic = LICENSE_PATH.read_text(encoding="utf-8")
    assert "CC BY-SA 4.0" in lic and "https://" in lic and "sha256" in lic


def test_missing_word_list_reports_unavailable(monkeypatch, tmp_path, caplog):
    monkeypatch.setattr(guard, "WORDS_PATH", tmp_path / "none.txt")
    guard._load.cache_clear()
    assert not vi_words_available() and not is_vi_word("bản đồ")
    assert sum("vi word list missing" in r.message for r in caplog.records) == 1  # gọi 2 lần vẫn 1 dòng


def test_word_list_is_read_nfc_lowercase(monkeypatch, tmp_path):
    f = tmp_path / "w.txt"
    f.write_text("bản đồ\ncà phê\n", encoding="utf-8")
    monkeypatch.setattr(guard, "WORDS_PATH", f)
    guard._load.cache_clear()
    assert vi_words_available() and is_vi_word("Bản Đồ") and is_vi_word("cà phê") and not is_vi_word("bản")
