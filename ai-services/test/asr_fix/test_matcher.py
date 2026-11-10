"""Lớp 2: dò chữ gần âm trong từ vựng của buổi, dưới các luật chống đổi nghĩa."""
import json
import time
from pathlib import Path

import pytest

from app.asr_fix import guard
from app.asr_fix.matcher import REPLACE_MIN, SUSPECT_MIN, MatchResult, Replacement, Suspect, Vocabulary, match
from app.asr_fix.vocab import build_vocabulary

KIT = Path(__file__).resolve().parents[2] / "evaluation" / "asr_fix" / "kit"


@pytest.fixture(autouse=True)
def _fresh_word_cache():
    """`guard._load` nạp một lần; test nào đổi WORDS_PATH không được để lại cache cho test sau."""
    guard._load.cache_clear()
    yield
    guard._load.cache_clear()


def _cv_text(f: dict) -> str:
    """Cách ghép của keo VoxHire (adapters/voxhire.py): summary, skills nối ", ", experience, education."""
    return "\n".join(t for t in (f.get("summary"), ", ".join(f.get("skills") or []), f.get("experience"),
                                 f.get("education")) if t)


def _kit_rows() -> list[dict]:
    return [json.loads(line) for line in (KIT / "cau-ghi-am.jsonl").read_text(encoding="utf-8").splitlines() if line]


def _vocab_of(profile: str) -> Vocabulary:
    profiles = {p["id"]: p for p in json.loads((KIT / "profiles.json").read_text(encoding="utf-8"))}
    p = profiles[profile]
    return Vocabulary(build_vocabulary(jd=p["jd_text"], cv=_cv_text(p["cv_fields"])))


def test_defaults_and_dataclasses():
    assert 0.5 <= SUSPECT_MIN < REPLACE_MIN <= 1.0  # giá trị cụ thể do Step 5 (đo nửa tune) chốt
    r = Replacement(start=0, end=2, original="a", replacement="b", score=0.9)
    assert MatchResult(text="b", replacements=(r,), suspects=(Suspect(span="x", term="y", score=0.7),)).text == "b"


@pytest.mark.parametrize("raw,terms,want", [
    ("Em dùng phát a pi để viết", ["FastAPI"], "Em dùng FastAPI để viết"),
    ("hạ tầng viết bằng tê ra phom", ["Terraform"], "hạ tầng viết bằng Terraform"),
    ("em dùng lăng chên", ["LangChain"], "em dùng LangChain"),
    ("Em dùng Fast API", ["FastAPI"], "Em dùng FastAPI"),
    ("lưu trong Postgre SQL nhé", ["PostgreSQL"], "lưu trong PostgreSQL nhé"),
    ("viết ét quy eo thuần", ["SQL"], "viết SQL thuần")])
def test_near_sound_terms_are_fixed(raw, terms, want):
    assert match(raw, Vocabulary(terms)).text == want


def test_replacement_records_span_and_score():
    raw = "Em dùng phát a pi để viết"
    r = match(raw, Vocabulary(["FastAPI"]))
    (rep,) = r.replacements
    assert raw[rep.start:rep.end] == rep.original == "phát a pi" and rep.replacement == "FastAPI"
    assert REPLACE_MIN <= rep.score <= 1.0


def test_kit_true_sentences_are_never_changed():  # 50 câu kit (cả 10 câu dài), từ vựng build_vocabulary của hồ sơ
    rows = _kit_rows()
    assert len(rows) == 50
    vocabs = {}
    for row in rows:
        vocab = vocabs.setdefault(row["profile"], _vocab_of(row["profile"]))
        r = match(row["text"], vocab)
        assert r.text == row["text"] and r.replacements == (), row["id"]


@pytest.mark.parametrize("raw,terms", [
    ("chuyên bán cát và đá", ["cache"]), ("em vẽ bản đồ nhiệt", ["pandas"]),
    ("Quán cà phê nhà em", ["Kafka"]), ("đọc nốt nhạc rất nhanh", ["Node.js"]),
    ("Bố em làm đốc công", ["Docker"]), ("em hơi rát họng", ["Rust"])])
def test_trap_words_stay(raw, terms):
    assert match(raw, Vocabulary(terms)).text == raw


def test_ban_do_is_left_to_layer_3():
    r = match("em vẽ bản đồ bằng Python", Vocabulary(["pandas"]))
    assert r.text == "em vẽ bản đồ bằng Python"
    assert any(s.term == "pandas" and s.span == "bản đồ" for s in r.suspects)


def test_negation_and_numbers_are_never_touched():
    assert match("em không dùng rê đít", Vocabulary(["Redis"])).text.count("không") == 1
    assert match("hết hạn sau mười phút", Vocabulary(["Redis", "middleware"])).text == "hết hạn sau mười phút"
    assert match("em chưa dùng phát a pi", Vocabulary(["FastAPI"])).text.startswith("em chưa dùng")
    assert match("em dùng phát a pi 3 lần", Vocabulary(["FastAPI"])).text.endswith("3 lần")


@pytest.mark.parametrize("raw,terms", [("Em dùng MySQL", ["PostgreSQL"]), ("em dùng Redux", ["Redis"]),
                                       ("viết bằng Flask", ["FastAPI"])])
def test_other_real_technology_is_never_rewritten(raw, terms):
    assert match(raw, Vocabulary(terms)).text == raw


def test_punctuation_and_case_around_spans_are_kept():
    assert match("Dạ, phát a pi.", Vocabulary(["FastAPI"])).text == "Dạ, FastAPI."
    assert match("(Fast API) nhé", Vocabulary(["FastAPI"])).text == "(FastAPI) nhé"


def test_span_never_straddles_punctuation():
    assert match("em dùng phát, a pi", Vocabulary(["FastAPI"])).text == "em dùng phát, a pi"


def test_empty_vocabulary_is_a_noop():
    v = Vocabulary([])
    assert v.empty and v.terms == ()
    r = match("Em dùng phát a pi", v)
    assert r.text == "Em dùng phát a pi" and r.replacements == () and r.suspects == ()
    assert match("", Vocabulary(["FastAPI"])).text == ""


def test_match_is_fast_after_warmup():  # câu 30 chữ, 60 thuật ngữ: lần gọi thứ hai < 0.2 s
    terms = [f"Tech{i}Lib" for i in range(55)] + ["FastAPI", "Terraform", "Redis", "Docker", "Kafka"]
    vocab = Vocabulary(terms)
    text = " ".join(["em dùng phát a pi để viết dịch vụ chạy trên hạ tầng rồi lưu vào bộ nhớ đệm"] * 3).split()
    text = " ".join(text[:30])
    match(text, vocab)
    t0 = time.perf_counter()
    match(text, vocab)
    assert time.perf_counter() - t0 < 0.2


def test_short_terms_need_an_exact_multi_word_sound():
    v = Vocabulary(["SQL", "RAG"])
    assert match("viết ét quy eo thuần", v).text == "viết SQL thuần"
    assert match("viết ét quy thuần", v).text == "viết ét quy thuần"  # gần âm nhưng sigla ngắn: chỉ khi khớp hệt
    assert match("em làm rác thôi", v).text == "em làm rác thôi"  # một chữ không bao giờ thành sigla


def test_latin_only_joins_same_letters_never_another_word():
    v = Vocabulary(["FastAPI", "PostgreSQL"])
    assert match("em dùng Fast API", v).text == "em dùng FastAPI"
    assert match("em dùng Fast Apple", v).text == "em dùng Fast Apple"
    assert match("em dùng fastapi", v).text == "em dùng fastapi"  # chỉ khác hoa/thường: giữ chữ gốc
    assert match("em dùng Post gre SQL", v).text == "em dùng PostgreSQL"


def test_latin_lookalike_is_only_suspect():
    r = match("em dùng Fastify", Vocabulary(["FastAPI"]))
    assert r.text == "em dùng Fastify" and r.replacements == ()


def test_phrase_entries_also_index_their_tech_tokens():
    v = Vocabulary(["Python/FastAPI services", "improve RAG pipelines"])
    assert "FastAPI" in v.terms and "RAG" in v.terms and "Python" in v.terms
    assert "improve" not in v.terms and "pipelines" not in v.terms and "services" not in v.terms
    assert match("em dùng phát a pi", v).text == "em dùng FastAPI"
    assert match("viết bằng Fast API", v).text == "viết bằng FastAPI"
    assert match("em làm a rờ gờ", v).text == "em làm a rờ gờ"  # "a rờ gờ" không phải cách đọc RAG


def test_phrase_entry_itself_stays_matchable():
    assert match("em dùng Machine Learn ing", Vocabulary(["Machine Learning"])).text == "em dùng Machine Learning"


def test_missing_word_list_never_replaces_vietnamese(monkeypatch):
    monkeypatch.setattr(guard, "vi_words_available", lambda: False)
    r = match("Em dùng phát a pi", Vocabulary(["FastAPI"]))
    assert r.text == "Em dùng phát a pi" and r.replacements == ()
    assert any(s.term == "FastAPI" for s in r.suspects)  # chỉ Suspect
    assert match("Em dùng Fast API", Vocabulary(["FastAPI"])).text == "Em dùng FastAPI"  # cụm Latin vẫn gộp


def test_vietnamese_word_in_list_is_only_suspect(tmp_path, monkeypatch):
    words = tmp_path / "w.txt"
    words.write_text("phát a pi\n" + "\n".join(f"từ{i}" for i in range(30)), encoding="utf-8")
    monkeypatch.setattr(guard, "WORDS_PATH", words)
    guard._load.cache_clear()
    r = match("Em dùng phát a pi", Vocabulary(["FastAPI"]))
    assert r.text == "Em dùng phát a pi" and r.replacements == ()
    assert any(s.span == "phát a pi" and s.term == "FastAPI" for s in r.suspects)


def test_single_accented_word_is_never_replaced():
    assert match("em dùng rê", Vocabulary(["Re"])).text == "em dùng rê"


def test_thresholds_are_parameters():
    raw = "em dùng phát a pi"
    assert match(raw, Vocabulary(["FastAPI"]), replace_min=0.95).text == raw
    r = match(raw, Vocabulary(["FastAPI"]), replace_min=0.95, suspect_min=0.5)
    assert r.replacements == () and r.suspects
    assert match(raw, Vocabulary(["FastAPI"]), replace_min=0.5).text == "em dùng FastAPI"


def test_replacements_do_not_overlap_best_first():
    r = match("em dùng phát a pi và tê ra phom", Vocabulary(["FastAPI", "Terraform"]))
    assert r.text == "em dùng FastAPI và Terraform" and len(r.replacements) == 2
    assert r.replacements[0].start < r.replacements[1].start


@pytest.mark.parametrize("raw,terms", [
    ("anh hỏi về em nhé", ["VM"]), ("em kể về em một chút", ["VM", "Kubernetes"]),
    ("à em", ["AM"]), ("em à", ["MA"]), ("tề ca", ["TK"]), ("bể em", ["BM"])])
def test_short_terms_never_match_a_common_phrase_that_only_sounds_like_the_letters(raw, terms):
    r = match(raw, Vocabulary(terms))
    assert r.text == raw and r.replacements == ()  # chữ thanh/dấu khác tên chữ cái: "về em" không phải "vê em"


@pytest.mark.parametrize("raw,terms,want", [
    ("viết ét quy eo thuần", ["SQL"], "viết SQL thuần"), ("viết Ét Quy Eo thuần", ["SQL"], "viết SQL thuần"),
    ("viết ét quy lờ thuần", ["SQL"], "viết SQL thuần"),  # biến thể L -> lờ
    ("em dùng a pê i nhé", ["API"], "em dùng API nhé"), ("kể về a em", ["AM"], "kể về AM"),
    ("tê ca", ["TK"], "TK"), ("bê em", ["BM"], "BM")])  # đúng tên chữ cái, kể cả dấu: vẫn thay
def test_short_terms_match_the_exact_letter_spelling(raw, terms, want):
    assert match(raw, Vocabulary(terms)).text == want


@pytest.mark.parametrize("raw,term", [
    ("Em dùng phát a pi để viết", "FastAPI"), ("hạ tầng viết bằng tê ra phom", "Terraform"),
    ("em dùng lăng chên", "LangChain"), ("Em dùng Fast API", "FastAPI"),
    ("lưu trong Postgre SQL nhé", "PostgreSQL"), ("viết ét quy eo thuần", "SQL")])
def test_plan_near_sound_cases_keep_their_score_at_or_above_replace_min(raw, term):
    """Điểm = 1 - số sửa / độ dài khoá, nên REPLACE_MIN 0,85 là "khớp hệt, hoặc một sửa trên khoá ≥ 7 ký tự". Một thay
    đổi của bảng gập IPA hay của sea_g2p làm đổi độ dài khoá sẽ làm test này đỏ thay vì lặng lẽ đổi hành vi."""
    (rep,) = match(raw, Vocabulary([term])).replacements
    assert rep.replacement == term and rep.score >= REPLACE_MIN


def test_ordinary_vietnamese_phrase_near_a_term_scores_below_replace_min():
    raw = "em hay làm việc bằng tay"
    r = match(raw, Vocabulary(["pandas"]), replace_min=0.5)
    (rep,) = r.replacements  # hạ ngưỡng thì mới thấy: điểm nằm ngay dưới REPLACE_MIN
    assert rep.original == "bằng tay" and 0.8 <= rep.score < REPLACE_MIN
    assert match(raw, Vocabulary(["pandas"])).text == raw
