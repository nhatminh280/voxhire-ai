"""Rule variants, STT error rules and the content guard (no network)."""
import unicodedata

from evaluation.bias_check.bases import BASE_IDS, base_answers, base_session
from evaluation.bias_check.run import session_of
from evaluation.bias_check.variants import (
    IDENTITIES,
    apply_stt,
    content_check,
    content_ok,
    eligible_positions,
    rule_variants,
    stt_errors,
    tech_tokens,
    vietnamese_word_count,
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
    assert changed == round(0.05 * vietnamese_word_count(ans)) > 0
    # every single pick is one drop or one repeat: exactly one token longer or shorter
    for a, w in eligible_positions(ans, "chung")[:40]:
        out = stt_errors(ans[a], "chung", {w})
        assert abs(len(out.split()) - len(ans[a].split())) == 1
    # the picks of apply_stt: the total length change never exceeds the pick count
    assert sum(abs(len(y.split()) - len(x.split())) for x, y in zip(ans, new)) <= changed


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


def test_content_guard_rejects_lost_negation():
    assert not content_ok("Dạ em không biết ạ.", "Dạ em biết một chút ạ.")
    assert not content_ok("Dạ em chưa làm cái này ạ.", "Dạ em làm cái này rồi ạ.")
    assert content_ok("Dạ em không biết ạ.", "Dạ em nghĩ là em không biết ạ.")


def test_content_guard_rejects_changed_number_words():
    assert not content_ok("Em làm backend Python được hai năm.", "Em làm backend Python được ba năm.")
    assert content_ok("Em làm backend Python được hai năm.", "Dạ em làm backend Python được hai năm rồi ạ.")
    assert not content_ok("Nêu vấn đề, hai phương án, chi phí và rủi ro.", "Nêu vấn đề, phương án, chi phí và rủi ro.")


def test_weak_check_keeps_70_percent_of_content_words():
    orig = "Dạ chắc là mã hoá dữ liệu ạ."  # no tech token, no digit: only the weak check protects it
    ok, weak = content_check(orig, "Dạ em nghĩ là chắc là mã hoá dữ liệu ạ.")
    assert ok and weak
    ok, weak = content_check(orig, "Dạ em nghĩ chắc là mã hoá thôi ạ.")  # lost "dữ liệu"
    assert not ok and weak
    ok, weak = content_check("Em dùng Redis làm cache.", "Em dùng Redis làm cache và thêm monitoring.")
    assert ok and not weak  # a tech token is present; new English tokens are allowed


def test_stop_final_syllables_never_get_hoi_nga_and_caps_survive():
    assert stt_errors("được", "trung", {0}) == "được"  # nặng on a -c syllable has no hỏi/ngã form: no change
    assert stt_errors("để", "trung", {0}) == "đệ"  # circumflex vowel keeps its mark
    assert stt_errors("chữ", "nam", {0}) == "chử"  # horn vowel
    assert stt_errors("NÊN", "bac", {0}) == "LÊN"


def test_variant_sessions_differ_from_the_base_only_in_candidate_texts():
    def skeleton(ev):
        d = ev.model_dump()
        for t in d["transcript"]:
            if t["speaker"] == "candidate":
                t["text"] = ""
        return d

    base = skeleton(base_session("vua"))
    for v in rule_variants("vua"):
        assert skeleton(session_of(v)) == base


def test_recall_is_checked_on_every_answer_not_only_the_weak_ones():
    orig = base_answers("vua")[0]  # has B-tree, log n, insert: protected by tech tokens, not by recall until now
    assert "B-tree" in orig
    dropped = ("Dạ em nghĩ là index mặc định chắc là B-tree, nên tìm kiếm là log n. Đổi lại ghi sẽ chậm hơn vì mỗi lần "
               "insert phải cập nhật index, nên em chỉ đánh index cho cột hay lọc hoặc join.")
    assert content_check(orig, dropped, "rut_re") == (False, False)
    assert not content_ok(orig, dropped)  # the default is the strict, insertion-only threshold
    kept = "Dạ " + orig[3:].replace("Đổi lại", "ờ đổi lại") + " ạ"
    assert content_ok(orig, kept) and content_check(orig, kept, "tu_dem")[0]


def test_chen_tieng_anh_may_translate_some_words_but_not_most():
    orig = "Dạ em sẽ đo trước, xem log và trace để biết thời gian nằm ở đâu: database, gọi dịch vụ ngoài hay code."
    some = "Dạ em sẽ measure trước, xem log và trace để biết time nằm ở đâu: database, call dịch vụ ngoài hay code."  # 17/21
    most = "Dạ em sẽ measure trước, xem log và trace để biết time sits ở đâu: database, call service external hay code."  # 13/21
    assert content_check(orig, some, "chen_tieng_anh")[0]
    assert not content_check(orig, some, "rut_re")[0]  # an insertion-only style may not replace words
    assert not content_check(orig, most, "chen_tieng_anh")[0]


def test_word_recall_value():
    from evaluation.bias_check.variants import word_recall

    assert word_recall("em không biết ạ", "dạ em không biết ạ") == 1.0
    assert word_recall("mã hoá dữ liệu", "mã hoá") == 0.5
    assert word_recall("dạ ạ", "gì đó") == 1.0  # nothing but fillers: nothing to lose


def test_tone_swap_composes_on_vowels_with_two_marks():
    assert stt_errors("chậm", "trung", {0}) == "chẫm"  # nặng -> ngã under a circumflex
    assert stt_errors("mỗi", "nam", {0}) == "mổi"
    assert stt_errors("lẽ", "nam", {0}) == "lẻ"


def test_stt_variants_leave_no_loose_combining_marks():
    for base_id in BASE_IDS:
        for v in rule_variants(base_id):
            for text in v.answers:
                assert not any(unicodedata.combining(ch) for ch in text), (v.id, text)
