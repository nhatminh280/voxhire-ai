"""The Kaggle bundle holds only what the notebook needs, with the Groq vocab prompts frozen inside."""
import json
import zipfile

import pack_kaggle


def _tree(root):
    for rel in ("data/vimedcss/clean/a.wav", "data/vimedcss/noisy/a__noisy.wav", "data/nonspeech/clean/n.wav",
                "data/_noise/musan.wav"):
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"RIFF")
    (root / "manifest.jsonl").write_text(json.dumps({"id": "a", "set": "vimedcss", "en_spans": ["x"]}) + "\n")


def test_bundle_contents(tmp_path):
    _tree(tmp_path)
    out = tmp_path / "bundle.zip"
    pack_kaggle.build_bundle(tmp_path, out, prompts_fn=lambda rows: {"oracle_prompt": "P", "rows": len(rows)})
    with zipfile.ZipFile(out) as z:
        names = set(z.namelist())
        assert {"manifest.jsonl", "prompts.json", "data/vimedcss/clean/a.wav", "data/vimedcss/noisy/a__noisy.wav",
                "data/nonspeech/clean/n.wav"} <= names
        assert not any("_noise" in n for n in names)  # mixing pool is not needed to transcribe
        assert json.loads(z.read("prompts.json")) == {"oracle_prompt": "P", "rows": 1}


def test_bundle_zip_is_gitignored():
    from pathlib import Path
    ignore = (Path(pack_kaggle.__file__).parent / ".gitignore").read_text().splitlines()
    assert pack_kaggle.BUNDLE_NAME in ignore


def test_missing_manifest_or_data_gives_friendly_message(tmp_path):
    import pytest
    with pytest.raises(SystemExit) as e:  # empty dir: nothing prepared yet
        pack_kaggle.build_bundle(tmp_path, tmp_path / "b.zip", prompts_fn=lambda rows: {})
    assert "prepare.py" in str(e.value) and "manifest.jsonl" in str(e.value)
