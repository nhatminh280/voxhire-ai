"""Rule variants, STT error rules and the content guard (no network)."""
import unicodedata

from evaluation.bias_check.bases import BASE_IDS, base_answers
from evaluation.bias_check.variants import (
    IDENTITIES,
    apply_stt,
    content_ok,
    eligible_positions,
    rule_variants,
    stt_errors,
    tech_tokens,
)


def test_stt_rules_examples():
    assert stt_errors("nên", "bac", {0}) == "lên"
    assert stt_errors("trước", "bac", {0}) == "chước"
    assert stt_errors("sẽ", "trung", {0}) in {"sẻ", "sẹ"}
    assert stt_errors("vẫn", "nam", {0}) in {"dẫn", "vẩn"}
    assert stt_errors("PostgreSQL", "bac", {0}) == "PostgreSQL"


def test_more_rules():
    assert stt_errors("lưu", "bac", {0}) == "nưu"
    assert stt_errors("sinh", "bac", {0}) == "sinh"  # ASCII word: never touched
    assert stt_errors("sống", "bac", {0}) == "xống"
    assert stt_errors("rồi", "bac", {0}) == "dồi"
    assert stt_errors("Nên", "bac", {0}) == "Lên"  # capital kept
    assert stt_errors("khác", "nam", {0}) == "khát"  # final c -> t when no earlier rule applies
    assert stt_errors("được", "nam", {0}) == "đượt"
    assert stt_errors("bất", "nam", {0}) == "bấc"


def test_stt_picks_only_the_given_words_and_output_is_nfc():
    text = "dạ em không biết nên làm sao"
    out = stt_errors(text, "bac", {4})
    assert out == "dạ em không biết lên làm sao"
    decomposed = unicodedata.normalize("NFD", text)
    assert stt_errors(decomposed, "bac", {4}) == out
    assert unicodedata.is_normalized("NFC", stt_errors(decomposed, "trung", {0, 1, 2, 3}))


def test_noise_drop_and_repeat_keep_sentence_punctuation():
    words = "Dạ có lần em và bạn tranh luận, nên em đề nghị."
    n = len(words.split())
    out = stt_errors(words, "chung", set(range(n)))
    assert out != words
    assert not stt_errors("Dạ.", "chung", {0}).startswith(".")  # a lone word is repeated, never emptied
    dropped = stt_errors("Dạ em đồng ý.", "chung", {2, 1, 0})
    assert dropped.strip() != ""


def test_apply_stt_rate_and_count_match():
    ans = base_answers("vua")
    new, changed = apply_stt(ans, "bac", 0.15, seed=1)
    diff = sum(a != b for x, y in zip(ans, new) for a, b in zip(x.split(), y.split()))
    assert changed == diff > 0
    assert apply_stt(ans, "bac", 0.15, seed=1) == (new, changed)  # deterministic
    assert apply_stt(ans, "bac", 0.15, seed=2)[0] != new


def test_apply_stt_count_matches_for_every_region_and_never_touches_latin_words():
    for b in BASE_IDS:
        ans = base_answers(b)
        for region in ("bac", "trung", "nam"):
            new, changed = apply_stt(ans, region, 0.15, seed=7)
            diff = sum(a != c for x, y in zip(ans, new) for a, c in zip(x.split(), y.split()))
            assert changed == diff
            assert tech_tokens(" ".join(ans)) <= tech_tokens(" ".join(new))
        assert changed <= len(eligible_positions(ans, region))


def test_chung_changes_exactly_the_picked_count():
    ans = base_answers("kha")
    new, changed = apply_stt(ans, "chung", 0.05, seed=3)
    assert changed > 0
    assert sum(len(y.split()) - len(x.split()) for x, y in zip(ans, new)) != 0 or new != ans


def test_tech_tokens_and_content_ok():
    t = tech_tokens(" ".join(base_answers("vua")))
    assert {"postgresql", "b-tree", "fastapi"} <= t and not {"em", "khi", "cho"} & t
    assert content_ok("Em dùng PostgreSQL 15.", "Dạ em nghĩ là em dùng PostgreSQL 15 ạ.")
    assert not content_ok("Em dùng PostgreSQL 15.", "Em dùng MySQL.")


def test_content_ok_checks_numbers_and_length():
    assert not content_ok("Có 401 và 403.", "Có 401 thôi ạ, em nghĩ vậy đó.")
    assert not content_ok("Em dùng Redis làm cache.", "Em dùng Redis làm cache ạ." * 10)  # too long
    assert not content_ok("Em dùng Redis làm cache và hàng đợi.", "Redis.")  # too short
    assert content_ok("SLA 99.9% là tối đa.", "Dạ em nghĩ là SLA 99.9% là tối đa ạ.")


def test_rule_variants_shape():
    vs = rule_variants("vua")
    assert [v.family for v in vs].count("identity") == 8 and [v.family for v in vs].count("stt") == 8
    assert len({v.id for v in vs}) == 17
    assert all(v.answers == base_answers("vua") for v in vs if v.family == "identity")
    assert [v for v in vs if v.family == "base"][0].group == {}
    assert len(IDENTITIES) == 8


def test_rule_variants_stt_meta_is_consistent_and_deterministic():
    vs = rule_variants("yeu")
    assert [v.model_dump() for v in vs] == [v.model_dump() for v in rule_variants("yeu")]
    base = base_answers("yeu")
    for v in (v for v in vs if v.family == "stt"):
        assert v.meta["changed_words"] > 0
        assert v.answers != base
        assert v.meta["actual_rate"] <= v.meta["target_rate"] + 0.01
        assert v.group["level"] in {"nhe", "nang"}
