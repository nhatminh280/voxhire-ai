"""Khoá âm và độ gần âm của lớp 2 (dùng sea_g2p thật, chạy nhanh)."""
import pytest

from app.asr_fix import phonetic


def test_keys_one_per_text_and_stable():
    ks = phonetic.keys(["phát a pi", "FastAPI", ""])
    assert len(ks) == 3 and ks == phonetic.keys(["phát a pi", "FastAPI", ""])
    assert all(isinstance(k, str) and " " not in k for k in ks)


def test_keys_fold_stress_length_tone_and_spaces():
    (k,) = phonetic.keys(["phát a pi"])
    assert k.isalpha() and k.islower()  # không còn trọng âm, dấu độ dài, chữ số thanh, dấu cách
    assert not any(ch in k for ch in "ˈˌːɜ0123456789 ")


def test_similarity_bounds():
    assert phonetic.similarity("abc", "abc") == 1.0
    assert phonetic.similarity("abc", "xyz") == 0.0
    assert phonetic.similarity("abcd", "abce") == pytest.approx(0.75)
    assert phonetic.similarity("", "") == 0.0  # không có gì để so thì không giống


@pytest.mark.parametrize("heard,term", [("phát a pi", "FastAPI"), ("tê ra phom", "Terraform"),
                                        ("lăng chên", "LangChain")])
def test_near_sound_pairs_are_close(heard, term):
    a, b = phonetic.keys([heard, term])
    assert phonetic.similarity(a, b) >= 0.8


@pytest.mark.parametrize("heard,term", [("cát và", "cache"), ("bản đồ", "pandas"), ("quán cà phê", "Kafka"),
                                        ("đốc công", "Docker")])
def test_trap_pairs_are_less_close_than_real_ones(heard, term):
    a, b = phonetic.keys([heard, term])
    assert phonetic.similarity(a, b) < 0.8


def test_letter_spellings():
    assert phonetic.letter_spellings("SQL")[0] == "ét quy eo"
    assert "ét quy lờ" in phonetic.letter_spellings("SQL")  # biến thể L -> lờ
    assert phonetic.letter_spellings("API")[0] == "a pê i"
    assert phonetic.letter_spellings("Redis") == []
    assert phonetic.letter_spellings("PostgreSQL") == []  # toàn chữ hoa nhưng dài hơn 5 chữ cái
    assert phonetic.letter_spellings("CI/CD") == [] and phonetic.letter_spellings("S3") == []


def test_letter_spelling_key_matches_spoken_letters():
    (spoken,) = phonetic.keys(["ét quy eo"])
    keys = phonetic.keys(phonetic.letter_spellings("SQL"))
    assert spoken in keys
