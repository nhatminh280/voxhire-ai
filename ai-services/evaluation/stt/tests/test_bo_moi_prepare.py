"""Tests for the FLEURS vi + vi-asr-tech-test loaders and clean-only `main` (no network)."""
import subprocess

import pytest

import prepare as pp


def test_candidates_fleurs_uses_raw_transcription():
    rows = [{"id": 7, "raw_transcription": "Đối với Springboks, trận này.",
             "transcription": "đối với springboks trận này", "num_samples": 32000}]
    out = pp.candidates_fleurs(rows)
    assert out == [{"source_id": "7", "text": "Đối với Springboks, trận này.", "duration_s": 2.0}]


def test_candidates_tech_keeps_text_and_duration():
    rows = [{"id": "a-1", "text": "xin chào", "duration": 3.5}]
    assert pp.candidates_tech(rows) == [{"source_id": "a-1", "text": "xin chào", "duration_s": 3.5}]


def test_candidates_drop_empty_text():
    fleurs = [{"id": 1, "raw_transcription": "  ", "transcription": "x"},
              {"id": 2, "raw_transcription": "có chữ", "transcription": "x"}]
    tech = [{"id": "a", "text": "", "duration": 1.0}, {"id": "b", "text": "ok", "duration": 1.0}]
    assert [c["source_id"] for c in pp.candidates_fleurs(fleurs)] == ["2"]
    assert [c["source_id"] for c in pp.candidates_tech(tech)] == ["b"]


def test_select_sample_fixed_seed_300_of_857():
    pool = [{"source_id": str(i), "text": f"t{i}", "duration_s": 1.0} for i in range(857)]
    a = pp.select_sample(pool, pp.N_FLEURS, pp.SEED)
    b = pp.select_sample(list(reversed(pool)), pp.N_FLEURS, pp.SEED)
    assert len(a) == 300
    assert [c["source_id"] for c in a] == [c["source_id"] for c in b]
    assert [c["source_id"] for c in a] == sorted(c["source_id"] for c in a)


def test_main_clean_only_sets_do_not_touch_vimedcss_files(tmp_path, monkeypatch):
    monkeypatch.setattr(pp, "HERE", tmp_path)
    monkeypatch.setattr(pp.shutil, "which", lambda _: "/usr/bin/ffmpeg")
    (tmp_path / "manifest.jsonl").write_bytes(b'{"id": "old"}\n')
    (tmp_path / "manifest.ids.jsonl").write_bytes(b'{"id": "old-ids"}\n')

    def fake_loader(n, seed, out_dir):
        return [{"source_id": "s1", "text": "xin chào", "duration_s": 1.5}]

    def boom(*a, **k):
        raise AssertionError("must not run for clean-only sets")

    monkeypatch.setattr(pp, "load_fleurs", fake_loader)
    monkeypatch.setattr(pp, "load_techtest", fake_loader)
    monkeypatch.setattr(pp, "load_noise_pool", boom)
    monkeypatch.setattr(pp, "make_degraded", boom)
    monkeypatch.setattr(pp, "make_nonspeech", boom)

    assert pp.main(["--out", str(tmp_path / "data"), "--sets", "fleurs,techtest"]) == 0

    assert (tmp_path / "manifest.jsonl").read_bytes() == b'{"id": "old"}\n'
    assert (tmp_path / "manifest.ids.jsonl").read_bytes() == b'{"id": "old-ids"}\n'
    for s in ("fleurs", "techtest"):
        full = (tmp_path / f"manifest.{s}.jsonl").read_text(encoding="utf-8")
        ids = (tmp_path / f"manifest.ids.{s}.jsonl").read_text(encoding="utf-8")
        assert f'"id": "{s}-s1"' in full and "xin chào" in full
        assert f'"id": "{s}-s1"' in ids and "xin chào" not in ids


def test_undecodable_mp3_stops_with_the_id(tmp_path, monkeypatch):
    import pyarrow as pa
    import pyarrow.parquet as pq

    table = pa.table({
        "id": ["bad-clip"], "text": ["xin chào"], "duration": [1.0],
        "audio": [{"bytes": b"not-an-mp3", "path": "x.mp3"}],
    })
    pq_path = tmp_path / "t.parquet"
    pq.write_table(table, pq_path)

    class FakeFS:
        def __init__(self, *a, **k):
            pass

        def open(self, path):
            return open(pq_path, "rb")

    import huggingface_hub
    monkeypatch.setattr(huggingface_hub, "HfFileSystem", FakeFS)

    def bad_decode(raw, dst):
        raise subprocess.CalledProcessError(1, "ffmpeg")

    monkeypatch.setattr(pp, "to_wav16k", bad_decode)
    with pytest.raises(SystemExit) as e:
        pp.load_techtest(10, pp.SEED, tmp_path / "data")
    assert "techtest-bad-clip" in str(e.value)
