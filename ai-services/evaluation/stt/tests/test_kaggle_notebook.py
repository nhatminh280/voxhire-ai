"""The Kaggle notebook is self-contained, so its helper cell is exec'd here with fake segments (no GPU, no models)."""
import ast
import json
import re
import wave
from pathlib import Path
from types import SimpleNamespace

import pytest

import prepare
import run_groq

STT_DIR = Path(__file__).resolve().parents[1]
NOTEBOOK = STT_DIR / "kaggle_faster_whisper.ipynb"
MARKER = "# === HELPERS (tested) ==="


def _cells():
    return json.loads(NOTEBOOK.read_text())["cells"]


def _src(cell) -> str:
    return "".join(cell["source"])


@pytest.fixture(scope="module")
def nb():
    """Namespace after exec of the single helper cell."""
    helpers = [c for c in _cells() if c["cell_type"] == "code" and _src(c).startswith(MARKER)]
    assert len(helpers) == 1, "exactly one helper cell starting with the marker"
    ns: dict = {}
    exec(compile(_src(helpers[0]), "helper-cell", "exec"), ns)  # noqa: S102 (our own notebook)
    return SimpleNamespace(**ns)


def _fake_seg(text=" xin chào", **kw):
    base = dict(id=1, seek=0, start=0.0, end=2.5, text=text, tokens=[1, 2, 3], avg_logprob=-0.21,
                compression_ratio=1.1, no_speech_prob=0.02, words=None, temperature=0.0)
    base.update(kw)
    return SimpleNamespace(**base)


def _item(**kw):
    base = {"id": "vimedcss-x__noisy", "ref_id": "vimedcss-x", "set": "vimedcss", "cond": "noisy",
            "duration_s": 2.5, "prompt_kind": None}
    base.update(kw)
    return base


def test_notebook_is_valid_json_and_code_compiles():
    nbk = json.loads(NOTEBOOK.read_text())
    assert nbk["nbformat"] == 4
    for c in nbk["cells"]:
        if c["cell_type"] == "code":
            assert not c.get("outputs"), "commit the notebook without outputs"
            # drop IPython magics / shell lines before parsing
            code = "\n".join(l for l in _src(c).splitlines() if not l.lstrip().startswith(("!", "%")))
            ast.parse(code)


def test_record_matches_groq_format(nb):
    segs = [_fake_seg(), _fake_seg(" tôi dùng FastAPI", start=2.5, end=5.0)]
    rec = nb.make_record(_item(), "fw-whisper-v3", "Systran/faster-whisper-large-v3", "plain", segs, 0.8123456)
    groq = run_groq.make_record(_item(), "groq-v3", "plain", {"text": "x", "segments": [{}]}, 0.8, 0)
    assert set(rec) == set(groq)
    assert set(rec["segments"][0]) == set(run_groq.SEGMENT_KEYS) == set(nb.SEGMENT_KEYS)
    assert rec["text"] == " xin chào tôi dùng FastAPI"
    assert rec["segments"][1]["text"] == " tôi dùng FastAPI" and rec["segments"][1]["start"] == 2.5
    assert rec["config"] == "fw-whisper-v3" and rec["mode"] == "plain"
    assert rec["model"] == "Systran/faster-whisper-large-v3"
    assert rec["latency_s"] == pytest.approx(0.812, abs=1e-3) and rec["retries_429"] == 0
    assert rec["duration_s"] == 2.5
    # nothing but the whitelisted fields leaves a segment (tokens etc. are dropped)
    assert "tokens" not in rec["segments"][0]
    json.dumps(rec, ensure_ascii=False)  # serialisable


def test_record_with_no_segments_is_empty_text(nb):
    rec = nb.make_record(_item(set="nonspeech", id="nonspeech-001", ref_id="nonspeech-001", cond="clean"),
                         "fw-phowhisper-large", "m", "vocab", [], 0.1)
    assert rec["text"] == "" and rec["segments"] == []


def test_transcribe_settings_are_the_fixed_ones(nb):
    kw = nb.TRANSCRIBE_KWARGS
    assert kw["beam_size"] == 5 and kw["temperature"] == 0 and kw["language"] == "vi" and kw["vad_filter"] is False
    # faster-whisper must not pre-filter: our own filter is measured on raw output
    assert kw["no_speech_threshold"] is None and kw["log_prob_threshold"] is None
    assert kw["compression_ratio_threshold"] is None


def test_configs_and_run_file_names(nb):
    assert [c for c, _ in nb.CONFIGS] == ["fw-phowhisper-large", "fw-whisper-v3"]
    assert dict(nb.CONFIGS)["fw-whisper-v3"] == "Systran/faster-whisper-large-v3"
    assert nb.run_file("fw-whisper-v3", "vocab") == "fw-whisper-v3-vocab.jsonl"
    assert nb.run_file("fw-phowhisper-large", "plain") == "fw-phowhisper-large-plain.jsonl"


def _wav(path: Path, seconds: float):
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(b"\x00\x00" * int(16000 * seconds))


def test_read_wav_gives_float32_in_range(nb, tmp_path):
    import numpy as np
    p = tmp_path / "a.wav"
    with wave.open(str(p), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(np.array([0, 16384, -32768], dtype=np.int16).tobytes())
    a = nb.read_wav(p)
    assert a.dtype == np.float32 and a.tolist() == [0.0, 0.5, -1.0]
    assert nb.wav_duration(p) == pytest.approx(3 / 16000)


def test_items_match_run_groq_build_items(nb, tmp_path):
    rows = [{"id": "vimedcss-a", "set": "vimedcss", "en_spans": ["x"]},
            {"id": "nonspeech-001", "set": "nonspeech", "kind": "silence_digital"}]
    for r in rows:
        for cond in (prepare.CONDITIONS if r["set"] == "vimedcss" else ("clean",)):
            _wav(prepare.wav_path(r["set"], r["id"], cond, tmp_path), 1.5)
    for mode in ("plain", "vocab", "vocabnat"):
        mine = nb.build_items(rows, tmp_path, mode)
        ref = run_groq.build_items(rows, tmp_path, mode, None)
        assert [(i["id"], i["ref_id"], i["set"], i["cond"], i["prompt_kind"], i["duration_s"]) for i in mine] == \
               [(i["id"], i["ref_id"], i["set"], i["cond"], i["prompt_kind"], i["duration_s"]) for i in ref]
        assert [Path(i["path"]) for i in mine] == [Path(i["path"]) for i in ref]


def test_prompt_for_follows_groq_logic(nb):
    prompts = {"oracle_prompt": "ORACLE", "it_prompt": "IT"}
    assert nb.prompt_for(_item(), "plain", prompts) is None
    assert nb.prompt_for(_item(), "vocab", prompts) == "ORACLE"
    assert nb.prompt_for(_item(set="nonspeech"), "vocab", prompts) == "IT"
    prompts["vocabnat_prompt"] = "NAT"
    assert nb.prompt_for(_item(), "vocabnat", prompts) == "NAT"  # the passage, not the list
    assert nb.prompt_for(_item(set="nonspeech"), "vocabnat", prompts) == "IT"


def test_resume_skips_written_ids_but_redoes_errors(nb, tmp_path):
    p = tmp_path / "x.jsonl"
    assert nb.read_done(p) == set()  # no file yet
    p.write_text(json.dumps({"id": "a", "text": ""}) + "\n" + json.dumps({"id": "b", "error": "boom"}) + "\n\n")
    assert nb.read_done(p) == {"a"}


def test_notebook_never_mentions_secrets():
    body = NOTEBOOK.read_text()
    assert not re.search(r"(hf_|gsk_)[A-Za-z0-9]{10,}", body)
