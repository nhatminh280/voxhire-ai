"""score_sets: ASCII-term rule and per-set scoring for the FLEURS / tech-test sets (clean only, plain and IT runs)."""
import json

import pytest

import score_sets
from run_groq import IT_PROMPT


def _write(path, rows):
    path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n")


def _manifest(tmp_path, texts, set_="techtest"):
    rows = [{"id": f"{set_}-{i}", "set": set_, "source_id": str(i), "text": t, "duration_s": 6.0} for i, t in enumerate(texts)]
    _write(tmp_path / f"manifest.{set_}.jsonl", rows)
    return tmp_path / f"manifest.{set_}.jsonl"


def _rec(config, mode, i, text, set_="techtest"):
    seg = {"start": 0, "end": 1, "text": text, "no_speech_prob": 0.05, "avg_logprob": -0.2, "compression_ratio": 1.1}
    return {"id": f"{set_}-{i}", "ref_id": f"{set_}-{i}", "set": set_, "cond": "clean", "config": config, "mode": mode,
            "model": "m", "prompt_kind": None, "duration_s": 6.0, "text": text, "segments": [seg] if text else [],
            "latency_s": 1.0, "retries_429": 0}


def _run(config, mode, texts, hyps, set_="techtest"):
    return [_rec(config, mode, i, h, set_) for i, h in enumerate(hyps)]


def test_is_vi_syllable():
    for w in "ba la to an em anh ai chi".split():
        assert score_sets.is_vi_syllable(w), w
    for w in ("docker deep learning snap grid web load file process search code app link email python sql").split():
        assert not score_sets.is_vi_syllable(w), w


def test_ascii_terms_keeps_digit_and_foreign_letters_drops_vi_and_pure_numbers():
    assert score_sets.ascii_terms("mình load cái file process mp3 ba 2024 và 4k") == ["load", "file", "process", "mp3", "4k"]


def test_ascii_terms_none_for_pure_vietnamese():
    assert score_sets.ascii_terms("văn hóa và bộ lạc cổ xưa") == []


def test_ascii_terms_keeps_order_and_repeats():
    assert score_sets.ascii_terms("docker rồi lại docker và react") == ["docker", "docker", "react"]


def test_load_refs_with_terms_adds_spans_in_memory_only(tmp_path):
    m = _manifest(tmp_path, ["mình dùng docker", "văn hóa cổ"])
    before = m.read_text()
    refs = score_sets.load_refs_with_terms(m)
    assert refs["techtest-0"]["en_spans"] == ["docker"] and refs["techtest-1"]["en_spans"] == []
    assert m.read_text() == before


def test_set_with_no_ascii_terms_gives_none_not_zero(tmp_path):
    texts = ["văn hóa và bộ lạc cổ xưa", "chúng tôi đi chợ sớm"]
    d = tmp_path / "techtest"
    d.mkdir()
    _write(d / "groq-v3-plain.jsonl", _run("groq-v3", "plain", texts, texts))
    res = score_sets.score_set(d, _manifest(tmp_path, texts))
    g = res["runs"]["groq-v3-plain"]["techtest/clean"]
    for block in ("raw", "filt"):
        assert g[block]["ascii_acc"] is None and g[block]["ascii_terms"] == 0
    assert res["facts"]["ascii_tokens_kept"] == 0


def test_ascii_acc_is_one_minus_cs_wer_over_scored_tokens(tmp_path):
    texts = ["mình dùng docker và react", "load file xong rồi"]
    hyps = ["mình dùng dốc cơ và react", "load file xong rồi"]  # 1 of 4 ASCII terms wrong
    d = tmp_path / "techtest"
    d.mkdir()
    _write(d / "groq-v3-plain.jsonl", _run("groq-v3", "plain", texts, hyps))
    g = score_sets.score_set(d, _manifest(tmp_path, texts))["runs"]["groq-v3-plain"]["techtest/clean"]
    assert g["raw"]["ascii_terms"] == 4 and g["raw"]["ascii_acc"] == pytest.approx(0.75)
    assert g["filt"]["ascii_acc"] == pytest.approx(0.75)


def test_score_set_reads_plain_and_it_runs_only(tmp_path):
    texts = ["mình dùng docker", "chúng tôi đi chợ"]
    d = tmp_path / "techtest"
    d.mkdir()
    _write(d / "groq-v3-plain.jsonl", _run("groq-v3", "plain", texts, texts))
    _write(d / "groq-v3-it.jsonl", _run("groq-v3", "it", texts, texts))
    _write(d / "groq-v3-vocab.jsonl", _run("groq-v3", "vocab", texts, texts))  # not a mode of the new sets
    _write(d / "scores.json", [{"x": 1}])
    _write(d / "prompts.json", [{"x": 1}])
    res = score_sets.score_set(d, _manifest(tmp_path, texts))
    assert set(res["runs"]) == {"groq-v3-plain", "groq-v3-it"}
    f = res["facts"]
    assert f["utts"] == 2 and f["minutes"] == pytest.approx(0.2)


def test_it_mode_counts_prompt_copy_plain_does_not(tmp_path):
    texts = ["mình dùng docker", "chúng tôi đi chợ"]
    copied = [texts[0], IT_PROMPT]
    d = tmp_path / "techtest"
    d.mkdir()
    _write(d / "groq-v3-it.jsonl", _run("groq-v3", "it", texts, copied))
    _write(d / "groq-v3-plain.jsonl", _run("groq-v3", "plain", texts, copied))
    runs = score_sets.score_set(d, _manifest(tmp_path, texts))["runs"]
    assert runs["groq-v3-it"]["techtest/clean"]["prompt_copy"] == 1
    assert runs["groq-v3-plain"]["techtest/clean"]["prompt_copy"] is None


def test_errored_run_is_kept_in_the_counts(tmp_path):
    texts = ["mình dùng docker", "chúng tôi đi chợ"]
    d = tmp_path / "techtest"
    d.mkdir()
    recs = _run("groq-v3", "plain", texts, texts)
    recs[1] = {"id": "techtest-1", "ref_id": "techtest-1", "set": "techtest", "cond": "clean", "error": "429"}
    _write(d / "groq-v3-plain.jsonl", recs)
    r = score_sets.score_set(d, _manifest(tmp_path, texts))["runs"]["groq-v3-plain"]
    assert r["errors"] == 1 and r["requests"] == 2 and r["techtest/clean"]["n"] == 1


def test_facts_count_kept_dropped_tops_and_digit_share(tmp_path):
    texts = ["load file docker ba la 2024", "load ba mp3"]
    d = tmp_path / "techtest"
    d.mkdir()
    _write(d / "groq-v3-plain.jsonl", _run("groq-v3", "plain", texts, texts))
    f = score_sets.score_set(d, _manifest(tmp_path, texts))["facts"]
    assert f["ascii_tokens_kept"] == 5 and f["ascii_tokens_dropped"] == 3  # load file docker load mp3 / ba la ba
    assert f["top_kept"][0] == ["load", 2] and f["top_dropped"][0] == ["ba", 2]
    assert f["digit_token_share"] == pytest.approx(2 / 9)  # 2024, mp3 of 9 tokens


def test_top_lists_are_capped_at_15(tmp_path):
    words = [f"w{chr(97 + i)}x" for i in range(20)]  # 20 distinct foreign words
    d = tmp_path / "techtest"
    d.mkdir()
    _write(d / "groq-v3-plain.jsonl", _run("groq-v3", "plain", [" ".join(words)], [" ".join(words)]))
    f = score_sets.score_set(d, _manifest(tmp_path, [" ".join(words)]))["facts"]
    assert len(f["top_kept"]) == 15


def test_main_writes_scores_json_with_sets_and_fw_meta(tmp_path, monkeypatch):
    texts = ["mình dùng docker", "chúng tôi đi chợ"]
    _manifest(tmp_path, texts)
    runs = tmp_path / "runs" / "bo-moi"
    (runs / "techtest").mkdir(parents=True)
    _write(runs / "techtest" / "groq-v3-plain.jsonl", _run("groq-v3", "plain", texts, texts))
    (runs / "fw-meta.json").write_text(json.dumps({"gpu": "T4"}))
    monkeypatch.setattr(score_sets, "STT_DIR", tmp_path)
    assert score_sets.main([]) == 0
    out = json.loads((runs / "scores.json").read_text())
    assert set(out["sets"]) == {"techtest"} and out["meta"] == {"fw": {"gpu": "T4"}}
    assert "groq-v3-plain" in out["sets"]["techtest"]["runs"]
