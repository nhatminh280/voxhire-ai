"""report.py / score.py merge every runs/*.jsonl: new configs appear in all tables, missing ones are simply absent."""
import json

import pytest

import report
import score

CONDS = ("clean", "noisy", "badmic")
TEXTS = ["xin chào các bạn", "tôi dùng docker hai năm", "chức năng của methionin", "bệnh nhân bị glaucoma nặng"]
SPANS = [[], ["docker"], ["methionin"], ["glaucoma"]]


def _write(path, rows):
    path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n")


def _manifest(tmp_path):
    rows = [{"id": f"vimedcss-{i}", "set": "vimedcss", "text": t, "en_spans": s, "duration_s": 4.0}
            for i, (t, s) in enumerate(zip(TEXTS, SPANS))]
    rows += [{"id": f"nonspeech-{i}", "set": "nonspeech", "kind": "silence_digital", "duration_s": 5.0} for i in range(2)]
    _write(tmp_path / "manifest.jsonl", rows)
    return tmp_path / "manifest.jsonl"


def _rec(config, mode, set_, ref_id, cond, text, *, conf=True, lat=1.0):
    did = ref_id if cond == "clean" else f"{ref_id}__{cond}"
    seg = {"start": 0, "end": 1, "text": text,
           "no_speech_prob": 0.05 if conf else None, "avg_logprob": -0.2 if conf else None,
           "compression_ratio": 1.1 if conf else None}
    return {"id": did, "ref_id": ref_id, "set": set_, "cond": cond, "config": config, "mode": mode, "model": "m",
            "prompt_kind": None, "duration_s": 4.0 if set_ == "vimedcss" else 5.0, "text": text,
            "segments": [seg] if text else [], "latency_s": lat, "retries_429": 0}


def _run(config, mode, *, wrong_every=0, conf=True, lat=1.0):
    out = []
    for i, t in enumerate(TEXTS):
        for cond in CONDS:
            hyp = t if not wrong_every or i % wrong_every else "sai hết"
            out.append(_rec(config, mode, "vimedcss", f"vimedcss-{i}", cond, hyp, conf=conf, lat=lat))
    for i in range(2):
        out.append(_rec(config, mode, "nonspeech", f"nonspeech-{i}", "clean", "", conf=conf, lat=lat))
    return out


@pytest.fixture()
def runs_dir(tmp_path):
    d = tmp_path / "runs"
    d.mkdir()
    (d / "prompts.json").write_text(json.dumps({
        "oracle_prompt": "x", "oracle_terms_in_prompt": ["docker"], "oracle_unique_terms": 3,
        "oracle_term_occurrences": 3, "oracle_occurrences_covered": 1, "oracle_prompt_tokens": 10,
        "it_prompt": "it", "it_prompt_tokens": 3, "token_budget": 200}))
    for mode in ("plain", "vocab"):
        _write(d / f"groq-turbo-{mode}.jsonl", _run("groq-turbo", mode, wrong_every=2))
        _write(d / f"groq-v3-{mode}.jsonl", _run("groq-v3", mode))
    return d


def _build(runs_dir, tmp_path):
    sc = score.score_all(runs_dir, _manifest(tmp_path))
    return sc, *report.build(sc, "2026-11-03")


def _wer_rows(md):
    return {l.split("|")[1].strip(): l for l in md.splitlines() if l.startswith("| `") and "WER" not in l[:3]}


def test_score_all_picks_up_every_run_file(runs_dir, tmp_path):
    _write(runs_dir / "fw-whisper-v3-plain.jsonl", _run("fw-whisper-v3", "plain"))
    _write(runs_dir / "azure-vi-plain.jsonl", _run("azure-vi", "plain", conf=False))
    _write(runs_dir / "scratch.jsonl", [{"x": 1}])  # not a <config>-<mode> run: ignored
    sc = score.score_all(runs_dir, _manifest(tmp_path))
    assert set(sc["runs"]) == {"groq-turbo-plain", "groq-turbo-vocab", "groq-v3-plain", "groq-v3-vocab",
                               "fw-whisper-v3-plain", "azure-vi-plain"}


def test_extra_runs_appear_in_every_table(runs_dir, tmp_path):
    _write(runs_dir / "fw-whisper-v3-plain.jsonl", _run("fw-whisper-v3", "plain", lat=0.4))
    _write(runs_dir / "fw-whisper-v3-vocab.jsonl", _run("fw-whisper-v3", "vocab", lat=0.5))
    _write(runs_dir / "fw-phowhisper-large-plain.jsonl", _run("fw-phowhisper-large", "plain", wrong_every=3))
    _write(runs_dir / "azure-vi-plain.jsonl", _run("azure-vi", "plain", conf=False, lat=2.0))
    _, md, warns = _build(runs_dir, tmp_path)
    # each section lists the new configs: WER, term accuracy, halluc, false drop, latency, cost
    sections = md.split("\n## ")
    for title in ("Kết quả ViMedCSS: WER", "Kết quả ViMedCSS: thuật ngữ", "Bịa trên clip", "Bộ lọc: cắt nhầm",
                  "Độ trễ", "Chi phí"):
        sec = next(s for s in sections if s.startswith(title))
        for cfg in ("fw-whisper-v3", "fw-phowhisper-large", "azure-vi"):
            assert f"`{cfg}`" in sec, f"{cfg} missing in section {title}"
    assert not warns


def test_groq_rows_unchanged_when_extras_are_added(runs_dir, tmp_path):
    _, base_md, _ = _build(runs_dir, tmp_path)
    _write(runs_dir / "fw-whisper-v3-plain.jsonl", _run("fw-whisper-v3", "plain"))
    _, more_md, _ = _build(runs_dir, tmp_path)
    base_rows, more_rows = _wer_rows(base_md), _wer_rows(more_md)
    for k, line in base_rows.items():
        if k.startswith("`groq"):
            assert more_rows[k] == line


def test_latency_is_grouped_by_host(runs_dir, tmp_path):
    _write(runs_dir / "fw-whisper-v3-plain.jsonl", _run("fw-whisper-v3", "plain", lat=0.4))
    _write(runs_dir / "azure-vi-plain.jsonl", _run("azure-vi", "plain", conf=False, lat=2.0))
    _, md, _ = _build(runs_dir, tmp_path)
    lat = next(s for s in md.split("\n## ") if s.startswith("Độ trễ"))
    for host in ("Groq", "Kaggle T4", "Azure"):
        assert host in lat
    # hosts are separate tables: a Groq row never shares a table with a Kaggle row
    tables = [t for t in lat.split("\n\n") if t.startswith("|")]
    assert len(tables) == 3
    for t in tables:
        assert len({("groq" in r, "fw-" in r, "azure" in r) for r in t.splitlines()[2:]}) == 1
    assert "chỉ so" in lat.lower()  # the within-one-host caveat stays


def test_cost_by_host(runs_dir, tmp_path):
    import run_azure
    _write(runs_dir / "fw-whisper-v3-plain.jsonl", _run("fw-whisper-v3", "plain"))
    _write(runs_dir / "azure-vi-plain.jsonl", _run("azure-vi", "plain", conf=False))
    sc, md, _ = _build(runs_dir, tmp_path)
    cost = next(s for s in md.split("\n## ") if s.startswith("Chi phí"))
    kaggle = next(l for l in cost.splitlines() if "`fw-whisper-v3`" in l)
    assert "$0,0000" in kaggle and "GPU" in cost  # free-tier GPU time, no API cost
    azure = next(l for l in cost.splitlines() if "`azure-vi`" in l)
    exp = sc["runs"]["azure-vi-plain"]["audio_s"] / 3600 * run_azure.AZURE_USD_PER_HOUR
    assert f"${report.fmt(exp, 4)}" in azure  # per second of audio, no 10 s minimum


def test_new_paired_comparisons(runs_dir, tmp_path):
    for cfg in ("fw-whisper-v3", "fw-phowhisper-large"):
        for mode in ("plain", "vocab"):
            _write(runs_dir / f"{cfg}-{mode}.jsonl", _run(cfg, mode, wrong_every=2 if "pho" in cfg else 0))
    _, md, _ = _build(runs_dir, tmp_path)
    for desc in ("`fw-whisper-v3`: vocab trừ plain", "`fw-phowhisper-large`: vocab trừ plain",
                 "plain: `fw-whisper-v3` trừ `groq-v3`", "vocab: `fw-whisper-v3` trừ `groq-v3`",
                 "`groq-v3`: vocab trừ plain"):  # existing comparison kept
        assert desc in md


def test_missing_configs_do_not_crash(runs_dir, tmp_path):
    (runs_dir / "groq-turbo-plain.jsonl").unlink()
    (runs_dir / "groq-turbo-vocab.jsonl").unlink()
    (runs_dir / "groq-v3-vocab.jsonl").unlink()  # only groq-v3 / plain left
    _, md, _ = _build(runs_dir, tmp_path)
    assert "`groq-v3` / plain" in md and "| `groq-turbo` /" not in md


def test_incomplete_run_is_dropped_with_warning(runs_dir, tmp_path):
    # a Kaggle run cut short has no non-speech clips: drop it with a warning instead of crashing
    _write(runs_dir / "fw-whisper-v3-plain.jsonl", [r for r in _run("fw-whisper-v3", "plain") if r["set"] != "nonspeech"])
    _, md, warns = _build(runs_dir, tmp_path)
    assert any("fw-whisper-v3-plain" in w for w in warns)


def test_notes_still_have_no_digits():
    assert not any(ch.isdigit() for n in report.HAND_NOTES for ch in n)
