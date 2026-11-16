"""Fixed rules: overall score, recommendation thresholds, quote matching."""

import pytest

from app.agents.inspector.domain.rules import (
    overall_from,
    recommendation_for,
    verified_quote,
    verify_quote,
)
from app.contracts import CompetencyScore, Recommendation


def test_overall_ignores_unassessed_and_renormalises():
    comps = [
        CompetencyScore(name="communication", score=4.0, weight=0.5),
        CompetencyScore(name="technical_depth", score=2.0, weight=0.5),
        CompetencyScore(
            name="collaboration", score=0.0, weight=0.0, assessed=False
        ),
    ]
    assert overall_from(comps) == 3.0


def test_overall_is_zero_when_nothing_assessed():
    comps = [CompetencyScore(name="communication", score=0.0, assessed=False)]
    assert overall_from(comps) == 0.0


@pytest.mark.parametrize(
    "score,rec",
    [
        (4.5, Recommendation.strong_hire),
        (4.3, Recommendation.strong_hire),
        (3.5, Recommendation.hire),
        (2.8, Recommendation.lean_hire),
        (1.8, Recommendation.no_hire),
        (1.7, Recommendation.strong_no_hire),
    ],
)
def test_recommendation_thresholds(score, rec):
    assert recommendation_for(score) is rec


def test_verify_quote_ignores_case_spacing_and_punctuation():
    assert verify_quote("Tôi  dùng Python, FastAPI.", ["tôi dùng python fastapi"])


def test_verify_quote_rejects_other_text():
    assert not verify_quote("tôi dùng java", ["tôi dùng python"])


_SRC_ASYNC = (
    "Nếu gọi requests trong async def thì nó sẽ bị chặn, chương trình chạy "
    "chậm hơn... Cụ thể bên trong FastAPI xử lý thế nào thì em chưa tìm "
    "hiểu kỹ."
)
_SRC_INDEX = (
    "Index giống như mục lục của cuốn sách... em chưa rõ lý do cụ thể, "
    "vì em ít khi tự đo."
)
_MULTI = (
    '"Nếu gọi requests trong async def thì nó sẽ bị chặn, chương trình chạy '
    "chậm hơn... Cụ thể bên trong FastAPI xử lý thế nào thì em chưa tìm hiểu "
    'kỹ." / "index giống như mục lục của cuốn sách... em chưa rõ lý do cụ thể '
    '[tại sao index nhiều quá]."'
)


_REAL = (
    '"Nếu gọi requests trong async def thì nó sẽ bị chặn, chương trình chạy '
    "chậm hơn... Cụ thể bên trong FastAPI xử lý thế nào thì em chưa tìm hiểu "
    'kỹ." / "index giống như mục lục của cuốn sách... em chưa rõ lý do cụ thể '
    '[tại sao index nhiều quá không tốt]."'
)


def test_verify_quote_accepts_fragments_from_two_turns():
    assert verify_quote(_MULTI, [_SRC_ASYNC, _SRC_INDEX])


def test_verify_quote_accepts_real_quote_with_seven_word_bracket():
    assert verify_quote(_REAL, [_SRC_ASYNC, _SRC_INDEX])


def test_verify_quote_rejects_when_one_fragment_is_altered():
    altered = _MULTI.replace("bên trong FastAPI", "bên ngoài FastAPI")
    assert altered != _MULTI
    assert not verify_quote(altered, [_SRC_ASYNC, _SRC_INDEX])


def test_verify_quote_ignores_bracketed_insertion():
    text = "em chưa rõ lý do cụ thể tại sao index nhiều quá không tốt"
    quote = "em chưa rõ lý do cụ thể tại sao index nhiều quá [giải thích thêm]"
    assert verify_quote(quote, [text])
    assert verify_quote("em chưa rõ [x] lý do cụ thể", ["em chưa rõ lý do cụ thể"])


def test_verify_quote_ellipsis_joins_parts_of_same_sentence():
    text = "Em dùng FastAPI để viết API cho dự án thanh toán của công ty cũ"
    assert verify_quote("Em dùng FastAPI... dự án thanh toán", [text])
    assert verify_quote("Em dùng FastAPI … công ty cũ", [text])
    assert not verify_quote("Em dùng FastAPI... dự án bán hàng", [text])


def test_verify_quote_slash_requires_spaces():
    texts = ["em dùng fastapi viết api", "dự án thanh toán của công ty"]
    assert verify_quote("em dùng fastapi / dự án thanh toán", texts)
    assert not verify_quote("em dùng fastapi/dự án thanh toán", texts)


def test_verify_quote_all_short_fragments_rejected():
    text = "em dùng fastapi để viết api cho dự án thanh toán"
    assert not verify_quote("em dùng... dự án", [text])
    assert not verify_quote("em dùng / dự án", [text])


def test_verify_quote_short_fragment_is_not_ignored():
    text = "em dùng fastapi để viết api"
    assert not verify_quote("em dùng fastapi / và rồi", [text])


def test_verify_quote_single_short_quote_still_matches():
    assert verify_quote("java...", ["tôi dùng java và python"])


_KAFKA = (
    "tôi đã dùng Kafka nhưng không phải trong production, "
    "chỉ ở dự án cá nhân"
)


def test_verify_quote_rejects_fabricated_long_bracket():
    quote = (
        "tôi đã dùng Kafka [và là chuyên gia Kafka 10 năm trong production]"
        " / chỉ ở dự án cá nhân"
    )
    assert not verify_quote(quote, [_KAFKA])


def test_verify_quote_rejects_bracket_longer_than_verified_text():
    quote = "tôi đã dùng Kafka [và là chuyên gia 10 năm]"
    assert not verify_quote(quote, [_KAFKA])


def test_verify_quote_rejects_unchecked_short_fragment():
    assert not verify_quote("tôi đã dùng Kafka ... rất giỏi", [_KAFKA])
    assert not verify_quote("tôi đã dùng Kafka ... trong production", [_KAFKA])


def test_verify_quote_bracket_cap_is_a_quarter_of_verified_words():
    text = " ".join(f"w{i}" for i in range(20))
    head = " ".join(f"w{i}" for i in range(12))
    assert verify_quote(f"{head} [một hai ba]", [text])
    assert not verify_quote(f"{head} [một hai ba bốn]", [text])


def test_verify_quote_bracket_cap_has_absolute_limit_of_ten_words():
    words = [f"w{i}" for i in range(60)]
    head = " ".join(words)
    ten = " ".join(f"n{i}" for i in range(10))
    eleven = " ".join(f"n{i}" for i in range(11))
    assert verify_quote(f"{head} [{ten}]", [head])
    assert not verify_quote(f"{head} [{eleven}]", [head])


def test_verify_quote_keeps_verbatim_quotes_with_separators():
    assert verify_quote("Em nghĩ... là Redis", ["Em nghĩ... là Redis"])
    assert verify_quote("em dùng... fastapi", ["em dùng fastapi"])
    assert verify_quote("return total / count", ["return total / count"])
    assert verify_quote("console.log(...args)", ["gọi console.log(...args)"])
    assert verify_quote("a / b", ["dùng a / b"])


# --- verified_quote: the text that may be stored as evidence ---------------


def test_verified_quote_step1_returns_raw_quote_unchanged():
    quote = "Tôi  dùng Python, FastAPI."
    assert verified_quote(quote, ["tôi dùng python fastapi"]) == quote


def test_verified_quote_none_when_not_verified():
    assert verified_quote("tôi dùng java", ["tôi dùng python"]) is None
    assert verified_quote("", ["tôi dùng python"]) is None


def test_verified_quote_drops_bracket_text():
    out = verified_quote(
        "em [không] biết dùng index cho bảng lớn",
        ["em biết dùng index cho bảng lớn trong production"],
    )
    assert out is not None
    assert "không" not in out
    assert "[" not in out and "]" not in out
    assert out == "em biết dùng index cho bảng lớn"


def test_verified_quote_real_quote_stores_only_verified_fragments():
    out = verified_quote(_REAL, [_SRC_ASYNC, _SRC_INDEX])
    assert out is not None
    assert "tại sao" not in out
    assert "[" not in out and "]" not in out
    assert " … " in out
    parts = out.split(" … ")
    assert len(parts) >= 2
    # every stored piece is itself backed by the sources
    for part in parts:
        assert verify_quote(part, [_SRC_ASYNC, _SRC_INDEX])
    assert out.startswith("Nếu gọi requests trong async def")
    assert out.endswith("em chưa rõ lý do cụ thể.")


def test_verify_quote_is_verified_quote_not_none():
    assert verify_quote(_REAL, [_SRC_ASYNC, _SRC_INDEX])
    assert not verify_quote("tôi dùng java", ["tôi dùng python"])


# --- M4: bracketed ellipsis is a separator ---------------------------------


def test_bracketed_ellipsis_is_a_separator():
    turns = ["Dạ.", "Em chưa nghĩ ra."]
    assert verify_quote("Dạ [...] Em chưa nghĩ ra", turns)
    assert verify_quote("Dạ [\u2026] Em chưa nghĩ ra", turns)
    out = verified_quote("Dạ [...] Em chưa nghĩ ra", turns)
    assert out is not None and "[" not in out


# --- M5: short fragment only if it is a whole source turn ------------------


def test_short_fragment_accepted_when_it_is_a_whole_turn():
    turns = ["Dạ.", "Em chưa nghĩ ra."]
    assert verify_quote("Dạ / Em chưa nghĩ ra", turns)
    assert verify_quote("Dạ ... Em chưa nghĩ ra", turns)


def test_short_fragment_rejected_when_only_part_of_a_turn():
    assert not verify_quote(
        "tôi đã dùng Kafka ... trong production", [_KAFKA]
    )
    assert not verify_quote("Dạ / Em chưa", ["Dạ.", "Em chưa nghĩ ra."])
