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


def _rows_by_section(md):
    """{(section heading, first cell): [rows]} for every table row: nothing overwrites anything."""
    out, head = {}, ""
    for l in md.splitlines():
        if l.startswith("#"):
            head = l.lstrip("# ").strip()
        elif l.startswith("| ") and not l.startswith("|---"):
            out.setdefault((head, l.split("|")[1].strip()), []).append(l)
    return out


def _groq_rows(md):
    return {k: v for k, v in _rows_by_section(md).items() if k[1].startswith("`groq-")}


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
    base = _groq_rows(base_md)
    assert len({k[0] for k in base}) >= 6  # WER, deltas, term accuracy, hallucination, false drop, latency, cost
    for cfg, mode in (("fw-whisper-v3", "plain"), ("fw-whisper-v3", "vocab"), ("azure-vi", "plain")):
        _write(runs_dir / f"{cfg}-{mode}.jsonl", _run(cfg, mode, conf=cfg != "azure-vi"))
    _, more_md, _ = _build(runs_dir, tmp_path)
    more = _groq_rows(more_md)
    for key, rows in base.items():
        if key[0].startswith("Chi phí"):  # cost table gained a host column only; same cells otherwise
            assert [r.replace("| Groq |", "|") for r in more[key]] == [r.replace("| Groq |", "|") for r in rows], key
        else:
            assert more[key] == rows, key


# Pinned numbers for the fixed fake Groq-only runs of the `runs_dir` fixture (hermetic: no runs/ needed).
PINNED_FAKE = {
    ("Kết quả ViMedCSS: WER và CER", "`groq-turbo` / plain"):
        "| `groq-turbo` / plain | 44,4% [0,0%-100,0%] | 44,4% | 39,8% | 44,4% [0,0%-100,0%] | 44,4% | 39,8% | 44,4% [0,0%-100,0%] | 44,4% | 39,8% |",
    ("Kết quả ViMedCSS: WER và CER", "`groq-v3` / vocab"):
        "| `groq-v3` / vocab | 0,0% [0,0%-0,0%] | 0,0% | 0,0% | 0,0% [0,0%-0,0%] | 0,0% | 0,0% | 0,0% [0,0%-0,0%] | 0,0% | 0,0% |",
    ("Chi phí", "`groq-turbo` / plain"): "| `groq-turbo` / plain | Groq | 14 | 0 | 58 | 140 | $0,0016 | $0,097 | 0 |",
    ("Chi phí", "`groq-v3` / vocab"): "| `groq-v3` / vocab | Groq | 14 | 0 | 58 | 140 | $0,0043 | $0,268 | 0 |",
}


def test_groq_only_report_numbers_are_pinned(runs_dir, tmp_path):
    _, md, _ = _build(runs_dir, tmp_path)
    rows = _rows_by_section(md)
    for key, line in PINNED_FAKE.items():
        assert rows[key][0] == line


# Pinned numbers of the real 2026-11-02 Groq plain/vocab runs (same values as the first committed report; the hallucination table
# gained the confidence-only column and the no_speech_prob > 0 share, the term table the FP columns, the false-drop table the split).
# Only checked when runs/scores.json exists.
PINNED_REAL = {
    'Kết quả ViMedCSS: WER và CER': [
        '| `groq-turbo` / plain | 24,1% [19,1%-29,8%] | 24,1% | 17,7% | 29,2% [23,8%-35,3%] | 29,2% | 21,8% | 26,0% [21,3%-31,4%] | 26,1% | 18,9% |',
        '| `groq-turbo` / vocab | 24,1% [19,6%-29,5%] | 24,1% | 17,6% | 29,0% [24,2%-34,3%] | 29,0% | 21,1% | 24,9% [20,6%-29,9%] | 25,0% | 17,9% |',
        '| `groq-v3` / plain | 22,4% [18,8%-26,5%] | 22,4% | 16,2% | 25,5% [21,4%-30,3%] | 25,3% | 18,0% | 22,4% [18,9%-26,5%] | 22,4% | 16,2% |',
        '| `groq-v3` / vocab | 26,4% [21,7%-32,0%] | 26,4% | 19,7% | 29,8% [24,6%-35,9%] | 29,8% | 22,4% | 32,3% [26,3%-39,0%] | 32,3% | 24,5% |',
    ],
    'Kết quả ViMedCSS: thuật ngữ code-switch (chưa lọc)': [
        '| `groq-turbo` / plain | clean | 58,7% | 34,9% | 109 | 35,1% (n=77) | 34,4% (n=32) | 1 | 3 | 94,1% |',
        '| `groq-turbo` / plain | noisy | 62,0% | 32,1% | 109 | 31,2% (n=77) | 34,4% (n=32) | 0 | 2 | 95,9% |',
        '| `groq-turbo` / plain | badmic | 63,0% | 31,2% | 109 | 28,6% (n=77) | 37,5% (n=32) | 0 | 2 | 95,7% |',
        '| `groq-turbo` / vocab | clean | 43,5% | 51,4% | 109 | 57,1% (n=77) | 37,5% (n=32) | 12 | 14 | 82,1% |',
        '| `groq-turbo` / vocab | noisy | 48,9% | 45,0% | 109 | 48,1% (n=77) | 37,5% (n=32) | 7 | 9 | 87,0% |',
        '| `groq-turbo` / vocab | badmic | 46,7% | 46,8% | 109 | 51,9% (n=77) | 34,4% (n=32) | 7 | 9 | 87,0% |',
        '| `groq-v3` / plain | clean | 64,1% | 33,0% | 109 | 33,8% (n=77) | 31,2% (n=32) | 2 | 4 | 91,8% |',
        '| `groq-v3` / plain | noisy | 67,4% | 28,4% | 109 | 28,6% (n=77) | 28,1% (n=32) | 1 | 3 | 93,0% |',
        '| `groq-v3` / plain | badmic | 63,0% | 32,1% | 109 | 31,2% (n=77) | 34,4% (n=32) | 1 | 3 | 93,8% |',
        '| `groq-v3` / vocab | clean | 48,9% | 46,8% | 109 | 51,9% (n=77) | 34,4% (n=32) | 6 | 8 | 87,7% |',
        '| `groq-v3` / vocab | noisy | 45,7% | 49,5% | 109 | 57,1% (n=77) | 31,2% (n=32) | 5 | 7 | 89,7% |',
        '| `groq-v3` / vocab | badmic | 48,9% | 46,8% | 109 | 50,6% (n=77) | 37,5% (n=32) | 7 | 9 | 86,4% |',
    ],
    'Bịa trên clip không lời': [
        '| `groq-turbo` / plain | 100,0% (40/40) | 0,0% (0/40) | 97,5% (39/40) | musan_noise: 30→0/30; silence_digital: 5→0/5; silence_hiss: 5→0/5 | blocklist 39, compression 1 | 0,00 / -0,35 | 0,0% (0/571) |',
        '| `groq-turbo` / vocab | 97,5% (39/40) | 17,5% (7/40) | 97,5% (39/40) | musan_noise: 29→6/30; silence_digital: 5→0/5; silence_hiss: 5→1/5 | blocklist 32 | 0,00 / -2,68 | 0,0% (0/369) |',
        '| `groq-v3` / plain | 100,0% (40/40) | 10,0% (4/40) | 100,0% (40/40) | musan_noise: 30→3/30; silence_digital: 5→0/5; silence_hiss: 5→1/5 | blocklist 36 | 1,00 / -1,10 | 100,0% (639/639) |',
        '| `groq-v3` / vocab | 100,0% (40/40) | 35,0% (14/40) | 80,0% (32/40) | musan_noise: 30→10/30; silence_digital: 5→0/5; silence_hiss: 5→4/5 | blocklist 18, no_speech 8 | 1,00 / -1,16 | 100,0% (381/381) |',
    ],
    'Bộ lọc: cắt nhầm trên câu có lời': [
        '| `groq-turbo` / plain | 3,0% (3: ảo giác 3, cắt nhầm thật 0) / 3,0% / 0,0% | 6,0% (6: ảo giác 6, cắt nhầm thật 0) / 6,0% / 0,0% | 6,0% (6: ảo giác 6, cắt nhầm thật 0) / 6,0% / 0,0% |',
        '| `groq-turbo` / plain | 9 | 0 | 9 |',
        '| `groq-turbo` / vocab | 2,0% (2: ảo giác 2, cắt nhầm thật 0) / 2,0% / 0,0% | 4,0% (4: ảo giác 4, cắt nhầm thật 0) / 4,0% / 0,0% | 3,0% (3: ảo giác 3, cắt nhầm thật 0) / 3,0% / 0,0% |',
        '| `groq-turbo` / vocab | 6 | 0 | 6 |',
        '| `groq-v3` / plain | 1,0% (1: ảo giác 1, cắt nhầm thật 0) / 1,0% / 0,0% | 3,0% (3: ảo giác 3, cắt nhầm thật 0) / 3,0% / 0,0% | 2,0% (2: ảo giác 2, cắt nhầm thật 0) / 2,0% / 0,0% |',
        '| `groq-v3` / plain | 3 | 0 | 3 |',
        '| `groq-v3` / vocab | 0,0% (0: ảo giác 0, cắt nhầm thật 0) / 0,0% / 0,0% | 1,0% (1: ảo giác 1, cắt nhầm thật 0) / 1,0% / 0,0% | 0,0% (0: ảo giác 0, cắt nhầm thật 0) / 0,0% / 0,0% |',
        '| `groq-v3` / vocab | 1 | 0 | 1 |',
    ],
    'Chi phí': [
        '| `groq-turbo` / plain | Groq | 340 | 0 | 2781 | 3660 | $0,0407 | $0,053 | 85 |',
        '| `groq-turbo` / vocab | Groq | 340 | 0 | 2781 | 3660 | $0,0407 | $0,053 | 171 |',
        '| `groq-v3` / plain | Groq | 340 | 0 | 2781 | 3660 | $0,1128 | $0,146 | 25 |',
        '| `groq-v3` / vocab | Groq | 340 | 0 | 2781 | 3660 | $0,1128 | $0,146 | 51 |',
    ],
}
GROQ4 = {f"{c}-{m}" for c in ("groq-turbo", "groq-v3") for m in ("plain", "vocab")}


def _real_scores():
    from pathlib import Path
    p = Path(__file__).resolve().parents[1] / "runs" / "scores.json"
    if not p.exists():
        pytest.skip("no runs/scores.json (hermetic checkout)")
    sc = json.loads(p.read_text())
    if not GROQ4 <= set(sc["runs"]):
        pytest.skip("real Groq runs not all present")
    return sc


def _pinned_rows(md, skip_mode=None):
    rows = _rows_by_section(md)
    return {h: [l for (hh, c), r in rows.items() if hh == h and c.startswith("`groq-") and not (skip_mode and f"/ {skip_mode} " in c + " ")
                for l in r] for h in PINNED_REAL}


def test_real_groq_runs_numbers_unchanged():
    sc = _real_scores()
    sc["runs"] = {k: v for k, v in sc["runs"].items() if k in GROQ4}  # the Groq-only case
    md, _ = report.build(sc, "2026-11-02")
    assert _pinned_rows(md) == PINNED_REAL


def test_real_plain_and_vocab_rows_unchanged_when_vocabnat_is_added():
    sc = _real_scores()
    if not {"groq-turbo-vocabnat", "groq-v3-vocabnat"} <= set(sc["runs"]):
        pytest.skip("real vocabnat runs not present")
    md, _ = report.build(sc, "2026-11-02")
    assert _pinned_rows(md, skip_mode="vocabnat") == PINNED_REAL


def test_disclosures_for_phowhisper_and_thresholds(runs_dir, tmp_path):
    _write(runs_dir / "fw-phowhisper-large-plain.jsonl", _run("fw-phowhisper-large", "plain"))
    _write(runs_dir / "fw-phowhisper-large-vocab.jsonl", _run("fw-phowhisper-large", "vocab"))
    _, md, _ = _build(runs_dir, tmp_path)
    for name in ("no_speech_threshold", "log_prob_threshold", "compression_ratio_threshold"):
        assert name in md  # faster-whisper internal filters are off, said explicitly
    warn = md.split("## Cảnh báo")[1]
    assert "bản tinh chỉnh" in warn and "initial_prompt" in warn and "chưa được kiểm chứng" in warn
    # a Groq-only report carries neither
    for f in runs_dir.glob("fw-*"):
        f.unlink()
    _, md2, _ = _build(runs_dir, tmp_path)
    assert "no_speech_threshold" not in md2 and "PhoWhisper-large là bản tinh chỉnh" not in md2


def test_azure_phrase_list_parity_is_stated(runs_dir, tmp_path):
    _, md0, _ = _build(runs_dir, tmp_path)
    assert "Phrase List" not in md0
    _write(runs_dir / "azure-vi-vocab.jsonl", _run("azure-vi", "vocab", conf=False))
    _, md, _ = _build(runs_dir, tmp_path)
    assert "Phrase List giữ parity với prompt Groq" in md
    assert "1/3 thuật ngữ oracle" in md  # the fixture prompt has 1 of 3 terms: count comes from prompts.json
    assert "224 token" in md


def test_unknown_host_is_not_costed_as_free(runs_dir, tmp_path):
    _write(runs_dir / "mystery-x-plain.jsonl", _run("mystery-x", "plain"))
    sc = score.score_all(runs_dir, _manifest(tmp_path))
    with pytest.raises(ValueError, match="mystery"):
        report.build(sc, "2026-11-03")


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
