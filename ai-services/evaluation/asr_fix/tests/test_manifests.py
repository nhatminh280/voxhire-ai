"""manifests.py: bộ câu ghi âm, layout của trang thu âm, từ vựng mô phỏng, dòng tech-test."""
import json
import re
from pathlib import Path

import pytest

from manifests import (KIT_ID, SPEAKER, ascii_candidates, kit_rows, kit_text_rows, load_kit, sim_vocab,
                       techtest_rows, vocab_for)

KIT = Path(__file__).resolve().parents[1] / "kit"


def _meta(sdir: Path, rows: list[dict]) -> None:
    sdir.mkdir(parents=True)
    (sdir / "meta.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")


def test_kit_has_50_sentences_and_5_profiles():
    rows, profiles = load_kit(KIT)
    assert len(rows) == 50 and len(profiles) == 5
    assert sum(r["kind"] == "long" for r in rows) == 10


def test_kit_rows_follow_recorder_layout(tmp_path):
    # data/nguoi1/meta.jsonl: s01 (file có), l03 (file có), s02 (file thiếu), x99 (id lạ); data/khac/ (tên lạ)
    sdir = tmp_path / "nguoi1"
    _meta(sdir, [{"id": "s01", "file": "nguoi1_s01.wav"}, {"id": "l03", "file": "nguoi1_l03.wav"},
                 {"id": "s02", "file": "nguoi1_s02.wav"}, {"id": "x99", "file": "nguoi1_x99.wav"}])
    for name in ("nguoi1_s01.wav", "nguoi1_l03.wav", "nguoi1_x99.wav"):
        (sdir / name).write_bytes(b"RIFF")
    _meta(tmp_path / "khac", [{"id": "s01", "file": "khac_s01.wav"}])
    (tmp_path / "khac" / "khac_s01.wav").write_bytes(b"RIFF")
    assert [r["id"] for r in kit_rows(KIT, tmp_path)] == ["nguoi1_l03", "nguoi1_s01"]
    assert kit_rows(KIT, tmp_path)[0]["question"] != ""   # câu dài mang câu hỏi


def test_kit_rows_fields_and_two_speakers_sorted(tmp_path):
    for sp in ("nguoi2", "nguoi1"):
        _meta(tmp_path / sp, [{"id": "s05", "file": f"{sp}_s05.m4a"}])
        (tmp_path / sp / f"{sp}_s05.m4a").write_bytes(b"x")
    rows = kit_rows(KIT, tmp_path)
    assert [r["id"] for r in rows] == ["nguoi1_s05", "nguoi2_s05"]
    r = rows[0]
    assert r["speaker"] == "nguoi1" and r["sentence"] == "s05" and r["audio"].endswith("nguoi1/nguoi1_s05.m4a")
    assert r["text"].startswith("Em cache") and r["terms"] == ["cache", "Redis"]
    assert r["kind"] == "multi_term" and r["profile"] == "p01" and r["question"] == ""


def test_kit_rows_empty_when_no_data_dir_or_meta(tmp_path):
    assert kit_rows(KIT, tmp_path / "missing") == []
    (tmp_path / "nguoi1").mkdir()
    (tmp_path / "nguoi9").mkdir()
    assert kit_rows(KIT, tmp_path) == []


def test_id_patterns():
    assert all(re.match(KIT_ID, i) for i in ("s01", "s40", "l10")) and not re.match(KIT_ID, "x99")
    assert re.match(SPEAKER, "nguoi1") and not re.match(SPEAKER, "nguoi0") and not re.match(SPEAKER, "khac")


def test_kit_text_rows_one_per_sentence_without_audio():
    rows = kit_text_rows(KIT)
    assert len(rows) == 50 and rows[0]["id"] == "s01" and rows[0]["audio"] is None
    assert rows[0]["speaker"] is None and rows[-1]["id"] == "l10"


def test_ascii_candidates_merge_runs():
    assert ascii_candidates("mô hình deep learning của em") == ["deep learning"]
    assert ascii_candidates("em bật chế độ snap to guide") == ["snap", "guide"]  # "to" giống âm tiết Việt: bị bỏ
    assert ascii_candidates("năm 2024 em dùng docker") == ["docker"]  # số thuần bị bỏ


def test_sim_vocab_is_seeded_and_realistic():
    terms, pool = [f"T{i}" for i in range(10)], [f"P{i}" for i in range(20)]
    v = sim_vocab(terms, pool, "techtest-1")
    assert v == sim_vocab(terms, pool, "techtest-1") and len(set(v) & set(terms)) == 7 and len(set(v) - set(terms)) == 5
    assert v != sim_vocab(terms, pool, "techtest-2")


def test_sim_vocab_ignores_pool_order_and_pool_terms_in_answer():
    terms, pool = ["A", "B"], ["B", "C", "D"]
    assert sim_vocab(terms, pool, "k") == sim_vocab(terms, list(reversed(pool)), "k")
    assert set(sim_vocab(terms, pool, "k")) - set(terms) == {"C", "D"}  # "B" nằm trong đáp án nên không thành thừa


def test_vocab_for_kit_uses_profile_vocabulary():
    rows, profiles = load_kit(KIT)
    row = {"profile": "p02", "text": "x", "terms": []}
    assert vocab_for(row, profiles, [], source="kit") == profiles["p02"]["vocabulary_realistic"]


def test_vocab_for_techtest_labelled_and_unlabelled():
    pool = [f"P{i}" for i in range(20)]
    lab = {"id": "techtest-1", "text": "dùng docker và kafka", "terms": ["Docker", "Kafka"], "labelled": True}
    unl = {"id": "techtest-2", "text": "dùng docker và kafka", "terms": [], "labelled": False}
    assert vocab_for(lab, {}, pool) == sim_vocab(["Docker", "Kafka"], pool, "techtest-1")
    assert vocab_for(unl, {}, pool) == sim_vocab(["docker", "kafka"], pool, "techtest-2")


def test_vocab_for_builder_is_default_and_builds_from_profile_jd_cv():
    from app.asr_fix.vocab import build_vocabulary
    _, profiles = load_kit(KIT)
    p = profiles["p01"]
    f = p["cv_fields"]
    cv = "\n".join(t for t in (f["summary"], ", ".join(f["skills"]), f["experience"], f["education"]) if t)
    got = vocab_for({"profile": "p01"}, profiles, [])
    assert got == vocab_for({"profile": "p01"}, profiles, [], source="builder") == build_vocabulary(jd=p["jd_text"], cv=cv)
    assert {"FastAPI", "Redis", "Kafka"} <= set(got)
    assert got != vocab_for({"profile": "p01"}, profiles, [], source="kit")  # not the hand-written list


def test_techtest_rows_with_and_without_labels(tmp_path):
    man = tmp_path / "m.jsonl"
    man.write_text("\n".join(json.dumps({"id": f"techtest-{i}", "set": "techtest", "text": f"câu {i}", "duration_s": 2.0})
                             for i in (1, 2, 3)) + "\n", encoding="utf-8")
    lab = tmp_path / "t.jsonl"
    lab.write_text(json.dumps({"id": "techtest-2", "terms": ["Kafka"], "checked": True}) + "\n"
                   + json.dumps({"id": "techtest-3", "terms": ["Redis"], "checked": False}) + "\n", encoding="utf-8")
    rows = techtest_rows(man, lab)
    assert [r["id"] for r in rows] == ["techtest-1", "techtest-2", "techtest-3"]
    assert [r["labelled"] for r in rows] == [False, True, False]   # nhãn chưa soát (checked False) thì chưa tính
    assert rows[1]["terms"] == ["Kafka"] and rows[0]["terms"] == []
    assert rows[0]["audio"].endswith("evaluation/stt/data/techtest/clean/techtest-1.wav")
    assert all(not r["labelled"] and r["terms"] == [] for r in techtest_rows(man, None))
    assert all(not r["labelled"] for r in techtest_rows(man, tmp_path / "missing.jsonl"))
