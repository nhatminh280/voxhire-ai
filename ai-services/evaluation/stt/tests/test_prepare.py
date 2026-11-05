"""Tests for text normalisation and id mapping of the STT benchmark data."""
import unicodedata

import normalize as nm
import prepare as pp


def test_normalize_keeps_tones_and_nfc():
    # Tone marks stay, punctuation goes, output is NFC.
    decomposed = unicodedata.normalize("NFD", "Xin chào, các bạn! Đây là Kubernetes.")
    out = nm.normalize(decomposed)
    assert out == "xin chào các bạn đây là kubernetes"
    assert unicodedata.is_normalized("NFC", out)
    # Words differing only by tone must not collapse.
    assert nm.normalize("ma") != nm.normalize("má")
    assert nm.normalize("  Hello---world \n  API's, 3.5 ") == "hello world apis 3 5"
    assert nm.normalize("") == ""
    assert nm.normalize("...") == ""


def _candidates(n=300):
    return [
        {"source_id": f"utt-{i:04d}", "text": f"cau so {i}", "duration_s": 3.0 + i % 7}
        for i in range(n)
    ]


def test_manifest_is_deterministic():
    a = pp.select_sample(_candidates(), 100, pp.SEED)
    b = pp.select_sample(list(reversed(_candidates())), 100, pp.SEED)
    assert [r["source_id"] for r in a] == [r["source_id"] for r in b]
    assert len(a) == 100
    rows_a = pp.build_rows("vimedcss", a, pp.SEED)
    rows_b = pp.build_rows("vimedcss", b, pp.SEED)
    assert [r["id"] for r in rows_a] == [r["id"] for r in rows_b]
    assert rows_a == rows_b
    # A different seed gives a different sample.
    c = pp.select_sample(_candidates(), 100, pp.SEED + 1)
    assert [r["source_id"] for r in c] != [r["source_id"] for r in a]
    # SNR alternates 5/10 dB, fixed by seed.
    assert {r["snr_db"] for r in rows_a} == {5, 10}
    assert [r["snr_db"] for r in rows_a[:4]] == [5, 10, 5, 10]


def test_degraded_ids_map_to_reference():
    rows = pp.build_rows("vimedcss", pp.select_sample(_candidates(), 20, pp.SEED), pp.SEED)
    ref_ids = {r["id"] for r in rows}
    for r in rows:
        assert pp.reference_id(r["id"]) == r["id"]
        for cond in ("noisy", "badmic"):
            did = pp.degraded_id(r["id"], cond)
            assert did != r["id"]
            assert pp.reference_id(did) in ref_ids
            assert pp.condition_of(did) == cond
        assert pp.condition_of(r["id"]) == "clean"
    # The wav path is derived from id and condition.
    assert str(pp.wav_path("vimedcss", rows[0]["id"], "noisy")).endswith(
        f"vimedcss/noisy/{rows[0]['id']}__noisy.wav"
    )
