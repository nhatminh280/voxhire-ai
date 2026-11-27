"""Kaggle bundle + notebook for the two new benchmark sets (fleurs, techtest): clean audio only, no GPU/network/real data."""
import ast
import json
import re
import sys
import wave
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

import pack_kaggle
import run_groq

STT_DIR = Path(__file__).resolve().parents[1]
NOTEBOOK = STT_DIR / "kaggle_faster_whisper_bo_moi.ipynb"
MARKER = "# === HELPERS (tested) ==="
SETS = ("fleurs", "techtest")


def _wav(path: Path, seconds: float = 1.0):
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(b"\x00\x00" * int(16000 * seconds))


def _tree(root: Path, sets=SETS, extra=True):
    """manifest.<set>.jsonl + data/<set>/clean/<id>.wav per set, plus old-bundle material that must be left out."""
    for s in sets:
        rows = [{"id": f"{s}-{i}", "set": s, "text": "xin chào"} for i in range(2)]
        (root / f"manifest.{s}.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
        for r in rows:
            _wav(root / "data" / s / "clean" / f"{r['id']}.wav")
    if extra:
        _wav(root / "data" / "vimedcss" / "clean" / "a.wav")
        _wav(root / "data" / "_noise" / "musan.wav")
        (root / "manifest.jsonl").write_text(json.dumps({"id": "a", "set": "vimedcss"}) + "\n")


# ---------- bundle ----------

def test_bundle_sets_contains_only_requested_sets_and_it_prompt(tmp_path):
    _tree(tmp_path)
    out = tmp_path / "b.zip"
    names = pack_kaggle.build_bundle_sets(tmp_path, out, SETS)
    with zipfile.ZipFile(out) as z:
        assert set(z.namelist()) == set(names)
        assert {"manifest.fleurs.jsonl", "manifest.techtest.jsonl", "prompts.json",
                "data/fleurs/clean/fleurs-0.wav", "data/techtest/clean/techtest-1.wav"} <= set(names)
        assert not any("vimedcss" in n or "_noise" in n for n in names)
        assert "manifest.jsonl" not in names
        assert json.loads(z.read("prompts.json")) == {"it_prompt": run_groq.IT_PROMPT}


def test_bundle_sets_only_one_set(tmp_path):
    _tree(tmp_path)
    names = pack_kaggle.build_bundle_sets(tmp_path, tmp_path / "b.zip", ("fleurs",))
    assert not any("techtest" in n for n in names)


def test_bundle_sets_missing_manifest_or_data_names_prepare(tmp_path):
    _tree(tmp_path, sets=("fleurs",))  # techtest never prepared
    with pytest.raises(SystemExit) as e:
        pack_kaggle.build_bundle_sets(tmp_path, tmp_path / "b.zip", SETS)
    msg = str(e.value)
    assert "prepare.py" in msg and "manifest.techtest.jsonl" in msg and "data/techtest" in msg
    assert "fleurs" not in msg.replace("prepare.py", "")  # only the missing names are listed


def test_bundle_sets_missing_everything(tmp_path):
    with pytest.raises(SystemExit) as e:
        pack_kaggle.build_bundle_sets(tmp_path, tmp_path / "b.zip", SETS)
    assert "prepare.py" in str(e.value)


def test_old_build_bundle_unchanged(tmp_path):
    (tmp_path / "data" / "vimedcss" / "clean").mkdir(parents=True)
    (tmp_path / "data" / "vimedcss" / "clean" / "a.wav").write_bytes(b"RIFF")
    (tmp_path / "manifest.jsonl").write_text(json.dumps({"id": "a", "set": "vimedcss"}) + "\n")
    out = tmp_path / "old.zip"
    names = pack_kaggle.build_bundle(tmp_path, out, prompts_fn=lambda rows: {"oracle_prompt": "P"})
    assert names[:2] == ["manifest.jsonl", "prompts.json"] and "data/vimedcss/clean/a.wav" in names
    assert pack_kaggle.BUNDLE_NAME == "kaggle_bundle.zip"
    assert pack_kaggle.AUDIO_SETS == ("vimedcss", "nonspeech")


def test_bo_moi_zip_name_is_gitignored():
    ignore = (STT_DIR / ".gitignore").read_text().splitlines()
    assert pack_kaggle.BUNDLE_NAME_BO_MOI == "kaggle_bundle_bo_moi.zip"
    assert pack_kaggle.BUNDLE_NAME_BO_MOI in ignore


def test_cli_sets_flag_builds_new_bundle_and_default_stays_old(tmp_path, monkeypatch, capsys):
    _tree(tmp_path)
    monkeypatch.setattr(pack_kaggle, "STT_DIR", tmp_path)
    out = tmp_path / "new.zip"
    monkeypatch.setattr(sys, "argv", ["pack_kaggle.py", "--sets", "fleurs,techtest", "--out", str(out)])
    assert pack_kaggle.main() == 0
    printed = capsys.readouterr().out
    assert "files" in printed and "MB" in printed
    assert "manifest.fleurs.jsonl" in zipfile.ZipFile(out).namelist()

    # --sets omitted: old path (old bundle through run_groq.build_prompts, here replaced to avoid a tokenizer download)
    seen = {}

    def fake_old(stt, o, *a):
        seen["out"] = o
        o.write_bytes(b"")
        return []

    monkeypatch.setattr(pack_kaggle, "build_bundle", fake_old)
    monkeypatch.setattr(sys, "argv", ["pack_kaggle.py"])
    pack_kaggle.main()
    assert seen["out"] == tmp_path / pack_kaggle.BUNDLE_NAME


def test_cli_sets_default_out_is_bo_moi_zip(tmp_path, monkeypatch):
    _tree(tmp_path)
    monkeypatch.setattr(pack_kaggle, "STT_DIR", tmp_path)
    monkeypatch.setattr(sys, "argv", ["pack_kaggle.py", "--sets", "fleurs,techtest"])
    assert pack_kaggle.main() == 0
    assert (tmp_path / "kaggle_bundle_bo_moi.zip").exists()


# ---------- notebook ----------

def _cells():
    return json.loads(NOTEBOOK.read_text())["cells"]


def _src(cell) -> str:
    return "".join(cell["source"])


@pytest.fixture(scope="module")
def nb():
    helpers = [c for c in _cells() if c["cell_type"] == "code" and _src(c).startswith(MARKER)]
    assert len(helpers) == 1
    ns: dict = {}
    exec(compile(_src(helpers[0]), "helper-cell", "exec"), ns)  # noqa: S102 (our own notebook)
    return SimpleNamespace(**ns)


def test_notebook_has_no_outputs_and_compiles_and_pins_revision():
    nbk = json.loads(NOTEBOOK.read_text())
    assert nbk["nbformat"] == 4
    for c in nbk["cells"]:
        if c["cell_type"] == "code":
            assert c["outputs"] == [] and c["execution_count"] is None
            ast.parse("\n".join(l for l in _src(c).splitlines() if not l.lstrip().startswith(("!", "%"))))
    code = "\n".join(_src(c) for c in nbk["cells"] if c["cell_type"] == "code")
    assert 'revision=REVISIONS[cfg]["revision"]' in code  # the model is loaded at the recorded Hugging Face sha
    assert "info.sha" in code and "model_info(" in code
    assert "kiendt/PhoWhisper-large-ct2" in code and "Systran/faster-whisper-large-v3" in code
    assert "fw-meta.json" in code and '"configs": REVISIONS' in code and '"transcribe_kwargs": TRANSCRIBE_KWARGS' in code
    assert "import run_groq" not in code and "import prepare" not in code  # self-contained
    assert not re.search(r"(hf_|gsk_)[A-Za-z0-9]{10,}", NOTEBOOK.read_text())


def test_notebook_markdown_mentions_license_and_private():
    md = "\n".join(_src(c) for c in _cells() if c["cell_type"] == "markdown")
    assert "CC BY-NC 4.0" in md and "Private" in md


def test_jobs_configs_and_settings(nb):
    assert nb.JOBS == (("fleurs", ("plain",)), ("techtest", ("plain", "it")))
    assert dict(nb.CONFIGS) == {"fw-phowhisper-large": "kiendt/PhoWhisper-large-ct2",
                                "fw-whisper-v3": "Systran/faster-whisper-large-v3"}
    kw = nb.TRANSCRIBE_KWARGS
    assert kw["beam_size"] == 5 and kw["temperature"] == 0 and kw["language"] == "vi" and kw["vad_filter"] is False
    assert kw["no_speech_threshold"] is None and kw["log_prob_threshold"] is None
    assert kw["compression_ratio_threshold"] is None
    assert nb.COMPUTE_TYPE == "float16"
    assert nb.run_file("fw-whisper-v3", "it") == "fw-whisper-v3-it.jsonl"
    assert nb.run_path("/o", "techtest", "fw-whisper-v3", "it") == Path("/o/techtest/fw-whisper-v3-it.jsonl")


def test_notebook_helpers_match_run_groq(nb, tmp_path):
    rows = {s: [{"id": f"{s}-{i}", "set": s, "text": "t"} for i in range(3)] for s in SETS}
    for s, rs in rows.items():
        for r in rs:
            _wav(tmp_path / "data" / s / "clean" / f"{r['id']}.wav", 1.5)
    for s, mode in (("fleurs", "plain"), ("techtest", "plain"), ("techtest", "it"), ("fleurs", "it")):
        mine = nb.build_items(rows[s], tmp_path / "data", mode)
        ref = run_groq.build_items(rows[s], tmp_path / "data", mode, None)
        key = lambda i: (i["id"], i["ref_id"], i["set"], i["cond"], i["prompt_kind"], i["duration_s"])  # noqa: E731
        assert [key(i) for i in mine] == [key(i) for i in ref] and len(mine) == 3
        assert [Path(i["path"]) for i in mine] == [Path(i["path"]) for i in ref]
        assert all(Path(i["path"]).parent == tmp_path / "data" / s / "clean" for i in mine)
    assert {i["prompt_kind"] for i in nb.build_items(rows["techtest"], tmp_path / "data", "plain")} == {None}
    assert {i["prompt_kind"] for i in nb.build_items(rows["techtest"], tmp_path / "data", "it")} == {"it-fixed"}


def test_prompt_for(nb):
    prompts = {"it_prompt": run_groq.IT_PROMPT}
    item = {"set": "techtest"}
    assert nb.prompt_for(item, "plain", prompts) is None
    assert nb.prompt_for(item, "it", prompts) == run_groq.IT_PROMPT


def test_record_keys_equal_run_groq_make_record(nb):
    item = {"id": "techtest-1", "ref_id": "techtest-1", "set": "techtest", "cond": "clean", "duration_s": 2.5,
            "prompt_kind": "it-fixed"}
    seg = SimpleNamespace(start=0.0, end=2.5, text=" xin chào", no_speech_prob=0.02, avg_logprob=-0.2,
                          compression_ratio=1.1, tokens=[1])
    rec = nb.make_record(item, "fw-whisper-v3", "Systran/faster-whisper-large-v3", "it", [seg], 0.5)
    groq = run_groq.make_record(item, "groq-v3", "it", {"text": "x", "segments": [{}]}, 0.5, 0)
    assert set(rec) == set(groq)
    assert set(rec["segments"][0]) == set(run_groq.SEGMENT_KEYS) == set(nb.SEGMENT_KEYS)
    assert rec["mode"] == "it" and rec["prompt_kind"] == "it-fixed" and rec["text"] == " xin chào"
    json.dumps(rec, ensure_ascii=False)


def test_find_manifest_root_needs_every_set_manifest(nb, tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    for d in (a, b):
        d.mkdir()
    (a / "manifest.fleurs.jsonl").write_text("")  # only one of the two: not a bundle
    (b / "manifest.fleurs.jsonl").write_text("")
    (b / "manifest.techtest.jsonl").write_text("")
    assert nb.find_manifest_root([tmp_path], SETS) == b
    assert nb.find_manifest_root([tmp_path / "none"], SETS) is None
    (b / "manifest.techtest.jsonl").unlink()
    assert nb.find_manifest_root([tmp_path], SETS) is None


def test_resume_skips_written_ids_but_redoes_errors(nb, tmp_path):
    p = tmp_path / "x.jsonl"
    assert nb.read_done(p) == set()
    p.write_text(json.dumps({"id": "a", "text": ""}) + "\n" + json.dumps({"id": "b", "error": "boom"}) + "\n\n")
    assert nb.read_done(p) == {"a"}

