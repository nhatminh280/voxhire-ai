"""scripts/fetch_vision_models.py: pins and failure behaviour, without the network."""
import hashlib
import importlib.util
import io
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "fetch_vision_models.py"
spec = importlib.util.spec_from_file_location("fetch_vision_models", SCRIPT)
fetch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fetch)


def test_three_models_with_pins():
    assert sorted(fetch.MODEL_FILES) == ["blaze_face_short_range.tflite", "efficientdet_lite2.tflite", "face_landmarker.task"]
    assert set(fetch.MODEL_SHA256) == set(fetch.MODEL_FILES)
    assert all(len(h) == 64 for h in fetch.MODEL_SHA256.values())
    assert all(u.startswith("https://storage.googleapis.com/mediapipe-models/") for u in fetch.MODEL_FILES.values())


def test_sha_mismatch_writes_nothing(tmp_path, monkeypatch):
    class Resp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(fetch, "_get", lambda url: Resp(b"not the model"))
    dest = tmp_path / "vm"
    assert fetch.main(["--dest", str(dest)]) == 1
    assert not dest.exists() or list(dest.iterdir()) == []


def test_good_download_writes_models_and_license(tmp_path, monkeypatch):
    payload = {"a.bin": b"one", "b.bin": b"two"}
    monkeypatch.setattr(fetch, "MODEL_FILES", {k: "https://example.invalid/" + k for k in payload})
    monkeypatch.setattr(fetch, "MODEL_SHA256", {k: hashlib.sha256(v).hexdigest() for k, v in payload.items()})

    class Resp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(fetch, "_get", lambda url: Resp(payload[url.rsplit("/", 1)[1]]))
    assert fetch.main(["--dest", str(tmp_path)]) == 0
    assert (tmp_path / "a.bin").read_bytes() == b"one" and (tmp_path / "b.bin").read_bytes() == b"two"
    assert "Apache License, Version 2.0" in (tmp_path / fetch.LICENSE_FILE).read_text()
