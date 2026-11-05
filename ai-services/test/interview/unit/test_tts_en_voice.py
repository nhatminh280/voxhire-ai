"""English spans are marked for the tts-vi English voice (en_voice=True)."""

import re

import pytest

from app.config import Settings
from app.infra import tts as tts_mod
from app.infra.tts import (
    VietnameseNormalizingTTS,
    _is_vi_syllable,
    _mark_english,
    _placeholder,
    build_tts,
    normalize_vietnamese_tts_text,
)


def _norm(text: str) -> str:
    return normalize_vietnamese_tts_text(text, en_voice=True)


# --- the placeholder must survive sea_g2p untouched -------------------------


def test_placeholder_survives_sea_g2p_normalizer():
    normalizer = tts_mod._vietnamese_normalizer()
    for idx in (0, 1, 7, 10, 25, 123):
        ph = _placeholder(idx)
        out = normalizer.normalize(f"tại sao chọn {ph}, và {ph}?")
        assert out == f"tại sao chọn {ph}, và {ph}?"


# --- syllable test ----------------------------------------------------------


@pytest.mark.parametrize(
    "word",
    ["ba", "an", "com", "hay", "trong", "nghe", "khong", "duoc", "quan",
     "giao", "ngoai", "nguoi", "tuyen", "a", "o", "gi", "ngh" + "i"],
)
def test_vietnamese_syllables(word):
    assert _is_vi_syllable(word)


@pytest.mark.parametrize(
    "word",
    ["docker", "pandas", "pipeline", "embedding", "api", "sql", "ok", "test",
     "kafka", "redis", "linux", "job", "web", "x", "c", "queue", "team"],
)
def test_english_words_are_not_syllables(word):
    assert not _is_vi_syllable(word)


# --- span detection and marking ---------------------------------------------


def test_marks_camelcase_and_keeps_question_mark():
    assert _norm("Tại sao chọn FastAPI?") == "tại sao chọn <en>FastAPI</en>?"


def test_marks_several_terms_keeps_vietnamese_untouched():
    out = _norm("Bạn đã dùng Docker, pandas hay PostgreSQL trong pipeline RAG?")
    assert out == (
        "bạn đã dùng <en>Docker</en>, <en>pandas</en> hay "
        "<en>PostgreSQL</en> trong <en>pipeline RAG</en>?"
    )


def test_ci_cd_and_hyphenated_terms_no_roman_numerals():
    out = _norm("Dùng CI/CD và scikit-learn")
    assert "<en>CI CD</en>" in out
    assert "<en>scikit-learn</en>" in out
    assert "trăm" not in out and "một" not in out


def test_symbol_languages_have_spoken_forms():
    assert "<en>C plus plus</en>" in _norm("Mình viết C++ nhiều năm")
    assert "<en>C sharp</en>" in _norm("Mình viết C# nhiều năm")
    assert "<en>dot net</en>" in _norm("Mình dùng .NET nhiều năm")


def test_digit_letter_mixes_are_english():
    out = _norm("Bạn dùng GPT-4 và Node.js chứ?")
    assert "<en>GPT-4</en>" in out
    assert "<en>Node.js</en>" in out


def test_numbers_still_normalized_by_sea_g2p():
    out = _norm("Năm 2024 mình có 3 dự án")
    assert out == "năm hai nghìn không trăm hai mươi bốn mình có ba dự án"
    assert "<en>" not in out


def test_number_with_unit_suffix_left_to_sea_g2p():
    out = _norm("Mình làm 15h mỗi ngày và nặng 60kg")
    assert "<en>" not in out


def test_unit_prefix_loanwords_stay_vietnamese():
    out = _norm("giảm từ 450 mili giây xuống 120 mili giây")
    assert "<en>" not in out and "mili giây" in out


def test_vietnamese_without_diacritics_stays_vietnamese():
    out = _norm("Ba an com trong nha hay ngoai duong")
    assert "<en>" not in out


def test_span_keeps_original_casing_and_hugging_face_is_one_run():
    out = _norm("Mình dùng Hugging Face để fine-tune")
    assert "<en>Hugging Face</en>" in out
    assert "<en>fine-tune</en>" in out


def test_vietnamese_word_splits_runs():
    out = _norm("Docker và Kubernetes")
    assert out == "<en>Docker</en> và <en>Kubernetes</en>"


def test_span_at_start_and_end():
    assert _norm("Docker là gì? Dùng API") == "<en>Docker</en> là gì? dùng <en>API</en>"


def test_trailing_period_not_swallowed():
    assert _norm("Mình thích Python.") == "mình thích <en>Python</en>."


def test_text_with_no_english_matches_plain_path():
    text = "Bạn có thể giới thiệu về bản thân không?"
    assert _norm(text) == normalize_vietnamese_tts_text(text)


def test_placeholder_lookalike_in_input_falls_back():
    text = f"Dùng FastAPI {_placeholder(0)}"
    assert normalize_vietnamese_tts_text(text, en_voice=True) == (
        normalize_vietnamese_tts_text(text)
    )


def test_exception_falls_back_to_plain_path(monkeypatch):
    def boom(text):
        raise RuntimeError("boom")

    monkeypatch.setattr(tts_mod, "_mark_english", boom)
    assert normalize_vietnamese_tts_text("Tôi dùng RAG.", en_voice=True) == (
        normalize_vietnamese_tts_text("Tôi dùng RAG.")
    )


def test_mangled_placeholder_falls_back(monkeypatch):
    class Mangler:
        def normalize(self, text):
            return re.sub(r"zxq[a-j]+zxq", "", text)

    monkeypatch.setattr(tts_mod, "_vietnamese_normalizer", lambda: Mangler())
    out = normalize_vietnamese_tts_text("Tại sao chọn FastAPI?", en_voice=True)
    assert "<en>" not in out


def test_log_never_contains_text(caplog):
    caplog.set_level("DEBUG")
    _norm("Bí mật FastAPI")
    assert "FastAPI" not in caplog.text and "Bí mật" not in caplog.text


# --- units, times, currency stay with sea_g2p (review I1) -------------------


@pytest.mark.parametrize(
    "text",
    [
        "Phỏng vấn lúc 9h30 sáng nhé",
        "Phỏng vấn lúc 14h nhé",
        "Tốc độ là 100 km/h",
        "Tốc độ là 5 m/s",
        "Băng thông 3 MB/s",
        "Mật độ 20 kg/m2",
        "Diện tích 2 m2",
        "Nhiệt độ 25°C",
        "Phí là 50 VND",
        "Phí là 2000 USD",
        "Mức lương 15 triệu VND",
        "Mạng 1Gbps và 100Mbps",
        "Nặng 60kg",
    ],
)
def test_numbers_units_currency_left_to_sea_g2p(text):
    out = _norm(text)
    assert "<en>" not in out
    assert out == normalize_vietnamese_tts_text(text)


def test_unit_after_number_does_not_hide_following_english():
    out = _norm("Cần 5 GB RAM cho Docker")
    assert "<en>Docker</en>" in out
    assert "<en>GB" not in out


def test_letter_led_tokens_with_digits_stay_english():
    assert "<en>GPT-4</en>" in _norm("Bạn dùng GPT-4 chứ?")


# --- Vietnamese abbreviations and slash/dot syllable joins ------------------


@pytest.mark.parametrize(
    "text",
    [
        "Gọi anh/em nhé",
        "Gọi Anh/em nhé",
        "Ba/me khỏe không",
        "Gồm sách, vở, v.v. nhé",
        "Ở TP.HCM nhé",
        "Ở TP. HCM nhé",
        "Ở HN và VN nhé",
        "Học THPT hoặc CNTT hoặc KHMT",
    ],
)
def test_vietnamese_joins_and_abbreviations_stay_vietnamese(text):
    assert "<en>" not in _norm(text)


# --- segment-count sanity (review I2) ---------------------------------------


def test_marked_sentence_has_few_segments():
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[4] / "tts-vi"))
    from audio import split_segments  # stdlib-only helper

    out = _norm("Bạn đã dùng Docker, pandas hay PostgreSQL trong pipeline RAG?")
    segments = split_segments(out)
    assert segments[1] == ("en", "Docker pandas")
    assert len(segments) <= 6


# --- one-arg call and en_voice=False keep today's behaviour -----------------


def test_default_and_false_keep_acronym_spelling():
    expected = "tôi dùng ây pi ai, a rờ ây gi, eo eo em và gi pi diu."
    text = "Tôi dùng API, RAG, LLM và GPU."
    assert normalize_vietnamese_tts_text(text) == expected
    assert normalize_vietnamese_tts_text(text, en_voice=False) == expected


def test_residual_sea_g2p_acronym_tags_never_leak_with_en_voice():
    # "X" is English by our rule; the Vietnamese word "ANH" is not an acronym.
    out = _norm("Dùng X và Docker")
    assert out.count("<en>") == out.count("</en>") == 2
    assert "<en>X</en>" in out and "<en>Docker</en>" in out


# --- wiring -----------------------------------------------------------------


def test_setting_defaults_true():
    assert Settings(_env_file=None).tts_vi_en_voice is True


def test_build_tts_passes_setting(monkeypatch):
    seen = []
    monkeypatch.setattr(
        tts_mod,
        "normalize_vietnamese_tts_text",
        lambda text, en_voice=False: seen.append(en_voice) or text,
    )
    monkeypatch.setattr(
        tts_mod.openai.TTS, "synthesize", lambda self, text, *, conn_options: None
    )
    for flag in (True, False):
        vi = build_tts(Settings(_env_file=None, tts_vi_en_voice=flag), "vi")
        assert isinstance(vi, VietnameseNormalizingTTS)
        vi.synthesize("Xin chào")
    assert seen == [True, False]
