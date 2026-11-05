"""Prepare STT benchmark data: sample, export 16 kHz wav, build degraded variants.

Run: `.venv/bin/python prepare.py` (see README.md). Sampling is fixed by SEED.
The gated source (GigaSpeech 2) is skipped when no HF_TOKEN is available.
"""
import argparse
import csv
import io
import json
import os
import random
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

import numpy as np
import soundfile as sf

HERE = Path(__file__).resolve().parent
DATA_DIR = HERE / "data"
SEED = 13  # Fixed seed from the brief
N_PER_SET = 100
N_NONSPEECH = 40
N_FLEURS = 300
SNRS = (5, 10)  # dB, alternating by utterance order
SR = 16000
NOISE_POOL_SIZE = 40  # MUSAN files used for mixing into utterances
NONSPEECH_NOISE_CLIPS = 30  # the rest of the 40 clips are silence

VIMEDCSS_REPO = "tensorxt/ViMedCSS"
MUSAN_REPO = "corypaik/musan"  # HF mirror of MUSAN/noise (CC BY 4.0), not gated
GIGA_REPO = "speechcolab/gigaspeech2"  # gated: needs HF_TOKEN + accepted terms
FLEURS_REPO = "google/fleurs"
TECH_REPO = "g-group-ai-lab/vi-asr-tech-test"
CLEAN_ONLY_SETS = ("fleurs", "techtest")  # clean audio only: no noisy/badmic variants, no no-speech clips

CONDITIONS = ("clean", "noisy", "badmic")


# ---------- ids and paths ----------

def degraded_id(ref_id: str, cond: str) -> str:
    """Id of a degraded variant; the clean variant keeps the reference id."""
    return ref_id if cond == "clean" else f"{ref_id}__{cond}"


def reference_id(any_id: str) -> str:
    """Reference utterance id for any id (reference or degraded)."""
    return any_id.split("__", 1)[0]


def condition_of(any_id: str) -> str:
    return any_id.split("__", 1)[1] if "__" in any_id else "clean"


def wav_path(set_name: str, ref_id: str, cond: str, root: Path = Path("data")) -> Path:
    """Wav path relative to `root`: <set>/<cond>/<id>[__cond].wav."""
    return Path(root) / set_name / cond / f"{degraded_id(ref_id, cond)}.wav"


# ---------- sampling (pure, tested) ----------

def select_sample(candidates: list[dict], n: int, seed: int) -> list[dict]:
    """Pick n utterances at random but fixed by seed; returned sorted by source_id."""
    pool = sorted(candidates, key=lambda r: r["source_id"])
    rng = random.Random(seed)
    return sorted(rng.sample(pool, min(n, len(pool))), key=lambda r: r["source_id"])


def slug(source_id: str) -> str:
    return "".join(c if c.isalnum() or c in "-" else "-" for c in source_id).strip("-")


def build_rows(set_name: str, sample: list[dict], seed: int, noise_ids: list[str] | None = None) -> list[dict]:
    """Build manifest rows: alternating 5/10 dB SNR and (if given) noise file + cut position."""
    rng = random.Random(f"{seed}:{set_name}:noise")
    rows = []
    for i, c in enumerate(sample):
        row = {
            "id": f"{set_name}-{slug(c['source_id'])}",
            "set": set_name,
            "source_id": c["source_id"],
            "text": c["text"],
            "duration_s": c["duration_s"],
        }
        if c.get("en_spans") is not None:
            row["en_spans"] = c["en_spans"]
        row["snr_db"] = SNRS[i % len(SNRS)]
        # Always draw 2 numbers so the random stream does not depend on noise_ids.
        pick, offset = rng.random(), rng.random()
        row["noise_id"] = noise_ids[int(pick * len(noise_ids))] if noise_ids else None
        row["noise_offset"] = round(offset, 6)
        rows.append(row)
    return rows


# ---------- audio ----------

def ffmpeg(*args: str, stdin: bytes | None = None) -> None:
    subprocess.run(
        ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y", *args],
        input=stdin, check=True,
    )


def to_wav16k(raw: bytes, dst: Path) -> float:
    """Decode any audio bytes to 16 kHz mono 16-bit wav; return duration in seconds."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    ffmpeg("-i", "pipe:0", "-ar", str(SR), "-ac", "1", "-c:a", "pcm_s16le", str(dst), stdin=raw)
    info = sf.info(dst)
    return info.frames / info.samplerate


def mix_at_snr(speech: np.ndarray, noise: np.ndarray, snr_db: float, offset: float) -> np.ndarray:
    """Mix noise into speech so that SNR (whole-utterance power) = snr_db. Noise loops if short."""
    n = len(speech)
    if len(noise) < n:
        noise = np.tile(noise, int(np.ceil(n / len(noise))))
    start = int(offset * (len(noise) - n))
    seg = noise[start:start + n].astype(np.float64)
    ps = float(np.mean(speech.astype(np.float64) ** 2))
    pn = float(np.mean(seg ** 2)) or 1e-12
    scale = np.sqrt(ps / (pn * 10 ** (snr_db / 10)))
    out = speech + scale * seg
    peak = float(np.max(np.abs(out)))
    if peak > 0.99:  # avoid clipping, keep the ratio
        out = out * (0.99 / peak)
    return out.astype(np.float32)


def make_badmic(src: Path, dst: Path) -> None:
    """Band-pass 300-3400 Hz, encode mp3 32 kbps, decode back to 16 kHz wav."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as td:
        mp3 = Path(td) / "x.mp3"
        ffmpeg("-i", str(src), "-af", "highpass=f=300,lowpass=f=3400",
               "-ar", str(SR), "-ac", "1", "-c:a", "libmp3lame", "-b:a", "32k", str(mp3))
        ffmpeg("-i", str(mp3), "-ar", str(SR), "-ac", "1", "-c:a", "pcm_s16le", str(dst))


def read_wav(path: Path) -> np.ndarray:
    audio, sr = sf.read(path, dtype="float32")
    assert sr == SR, f"{path}: sr={sr}"
    return audio


# ---------- data sources ----------

def load_noise_pool(out_dir: Path, seed: int) -> tuple[list[str], list[str]]:
    """Read MUSAN noise (HF mirror, ~700 MB) and export two disjoint file groups:
    a mixing pool (NOISE_POOL_SIZE) and a pool for no-speech clips. Returns both name lists."""
    import pyarrow.parquet as pq
    from huggingface_hub import HfFileSystem

    fs = HfFileSystem(token=False)  # public data: send no token, skip ~/.cache lookup
    files = sorted(fs.ls(f"datasets/{MUSAN_REPO}/noise", detail=False))
    pool_dir = out_dir / "_noise"
    pool_dir.mkdir(parents=True, exist_ok=True)
    # List names (path column) first so the pick is deterministic, then decode only chosen files.
    names: dict[str, tuple[str, int]] = {}
    for f in files:
        pf = pq.ParquetFile(fs.open(f))
        for rg in range(pf.metadata.num_row_groups):
            for j, p in enumerate(pf.read_row_group(rg, columns=["path"]).column("path").to_pylist()):
                names[Path(p).stem] = (f, rg)
    order = sorted(names)
    rng = random.Random(f"{seed}:musan")
    rng.shuffle(order)
    want_ns = order[:NONSPEECH_NOISE_CLIPS * 2]  # spare ones in case files are too short
    want_mix = order[len(want_ns):len(want_ns) + NOISE_POOL_SIZE]
    wanted = set(want_ns) | set(want_mix)
    by_group: dict[tuple[str, int], set[str]] = {}
    for n in wanted:
        by_group.setdefault(names[n], set()).add(n)
    for (f, rg), stems in sorted(by_group.items()):
        pf = pq.ParquetFile(fs.open(f))
        for r in pf.read_row_group(rg).to_pylist():
            stem = Path(r["path"]).stem
            if stem in stems and not (pool_dir / f"{stem}.wav").exists():
                to_wav16k(r["audio"]["bytes"], pool_dir / f"{stem}.wav")
    return want_mix, want_ns


def load_vimedcss(n: int, seed: int, out_dir: Path) -> list[dict]:
    """Take n utterances from the ViMedCSS test split (reads only the needed row groups)."""
    import pyarrow.parquet as pq
    from huggingface_hub import HfFileSystem, hf_hub_download

    meta = hf_hub_download(VIMEDCSS_REPO, "ViMedCSS-Metadata/test_set.csv", repo_type="dataset", token=False)
    cands = []
    with open(meta, encoding="utf-8") as fh:
        for r in csv.DictReader(fh):
            terms = [t.strip() for t in r["cs_terms_list"].split(";") if t.strip()]
            cands.append({"source_id": r["segment_id"], "text": r["segment_text"].strip(),
                          "duration_s": float(r["duration_seconds"]), "en_spans": terms})
    sample = select_sample(cands, n, seed)
    want = {c["source_id"] for c in sample}
    fs = HfFileSystem(token=False)  # public data: send no token, skip ~/.cache lookup
    shards = sorted(fs.glob(f"datasets/{VIMEDCSS_REPO}/data/test-*.parquet"))
    found = 0
    for shard in shards:
        pf = pq.ParquetFile(fs.open(shard))
        for rg in range(pf.metadata.num_row_groups):
            ids = pf.read_row_group(rg, columns=["segment_id"]).column("segment_id").to_pylist()
            if not want.intersection(ids):
                continue
            for r in pf.read_row_group(rg, columns=["segment_id", "audio"]).to_pylist():
                if r["segment_id"] in want:
                    rid = f"vimedcss-{slug(r['segment_id'])}"
                    dur = to_wav16k(r["audio"]["bytes"], out_dir / wav_path("vimedcss", rid, "clean", Path("."))) 
                    for c in sample:
                        if c["source_id"] == r["segment_id"]:
                            c["duration_s"] = round(dur, 3)
                    found += 1
    assert found == len(sample), f"missing audio: {found}/{len(sample)}"
    return sample


def load_gigaspeech2(n: int, seed: int, out_dir: Path) -> list[dict] | None:
    """GigaSpeech 2 vi/test (gated, ~1.5 GB tar.gz). Skipped without HF_TOKEN.

    UNTESTED ASSUMPTION (no access was available): test.tsv is '<utt_id>\\t<text>' and
    test.tar.gz holds <utt_id>.wav; text is already normalised (uppercase, no punctuation).
    """
    token = os.environ.get("HF_TOKEN")  # env only, never read from disk
    if not token:
        print("[gigaspeech2] GATED and no HF_TOKEN: skipped (see README.md for the access steps).")
        return None
    from huggingface_hub import hf_hub_download
    from huggingface_hub.errors import GatedRepoError, HfHubHTTPError

    try:
        tsv = hf_hub_download(GIGA_REPO, "data/vi/test.tsv", repo_type="dataset", token=token)
        tgz = hf_hub_download(GIGA_REPO, "data/vi/test.tar.gz", repo_type="dataset", token=token)
    except (GatedRepoError, HfHubHTTPError) as e:
        print(f"[gigaspeech2] no access ({type(e).__name__}): skipped.")
        return None
    cands = []
    with open(tsv, encoding="utf-8") as fh:
        for line in fh:
            parts = line.rstrip("\n").split("\t")
            if len(parts) >= 2 and parts[1].strip():
                cands.append({"source_id": parts[0], "text": parts[1].strip(), "duration_s": 0.0})
    sample = select_sample(cands, n, seed)
    want = {c["source_id"]: c for c in sample}
    with tarfile.open(tgz, "r:gz") as tf:
        for m in tf:
            stem = Path(m.name).stem
            if m.isfile() and stem in want:
                rid = f"gigaspeech2-{slug(stem)}"
                dur = to_wav16k(tf.extractfile(m).read(), out_dir / wav_path("gigaspeech2", rid, "clean", Path(".")))
                want[stem]["duration_s"] = round(dur, 3)
    missing = [k for k, c in want.items() if not c["duration_s"]]
    assert not missing, f"missing audio: {missing[:3]}"
    return sample


def candidates_fleurs(rows: list[dict]) -> list[dict]:
    """FLEURS rows -> candidates; raw_transcription keeps casing and punctuation. Empty text is dropped.

    `id` repeats across rows in the real file (347 ids for 857 rows), so source_id is
    "<id>-<row position>" and `row` records the position for the audio pass.
    """
    return [{"source_id": f"{r['id']}-{i}", "text": r["raw_transcription"].strip(),
             "duration_s": r.get("num_samples", 0) / SR, "row": i}
            for i, r in enumerate(rows) if r["raw_transcription"].strip()]


def candidates_tech(rows: list[dict]) -> list[dict]:
    """vi-asr-tech-test rows -> candidates. Empty text is dropped."""
    return [{"source_id": str(r["id"]), "text": r["text"].strip(), "duration_s": float(r["duration"]), "row": i}
            for i, r in enumerate(rows) if r["text"].strip()]


def _decode_clean(raw: bytes, dst: Path, rid: str) -> float:
    """to_wav16k, but any decode problem (ffmpeg error, unreadable wav, no audio) stops naming the clip."""
    try:
        dur = to_wav16k(raw, dst)
    except (subprocess.CalledProcessError, RuntimeError):  # sf.LibsndfileError is a RuntimeError
        raise SystemExit(f"không giải mã được {rid}")
    if dur <= 0:
        raise SystemExit(f"không giải mã được {rid}: độ dài {dur} s")
    return dur


def _load_clean_parquet(set_name: str, repo: str, shard: str, cols: list[str], to_cands,
                        n: int, seed: int, out_dir: Path) -> list[dict]:
    """Sample n rows of one parquet shard and export their audio as clean 16 kHz wav.

    Metadata columns are read first so the pick is fixed by seed; audio is decoded only for the pick.
    Rows are matched by position in the file (candidate["row"]), never by id.
    """
    import pyarrow.parquet as pq
    from huggingface_hub import HfFileSystem

    fs = HfFileSystem(token=False)  # public data: send no token, skip ~/.cache lookup
    pf = pq.ParquetFile(fs.open(f"datasets/{repo}/{shard}"))
    cands = to_cands(pf.read(columns=cols).to_pylist())
    seen: set[str] = set()
    for c in cands:
        assert c["source_id"] not in seen, f"duplicate source_id in {set_name}: {c['source_id']}"
        seen.add(c["source_id"])
    sample = select_sample(cands, n, seed)
    by_row = {c["row"]: c for c in sample}
    found = 0
    pos = 0  # position of the first row of the current row group
    for rg in range(pf.metadata.num_row_groups):
        audio = pf.read_row_group(rg, columns=["audio"]).column("audio").to_pylist()
        for i, a in enumerate(audio):
            c = by_row.get(pos + i)
            if c is None:
                continue
            rid = f"{set_name}-{slug(c['source_id'])}"
            dur = _decode_clean(a["bytes"], out_dir / wav_path(set_name, rid, "clean", Path(".")), rid)
            c["duration_s"] = round(dur, 3)  # measured from the wav
            found += 1
        pos += len(audio)
    assert found == len(sample), f"missing audio: {found}/{len(sample)}"
    return sample


def load_fleurs(n: int, seed: int, out_dir: Path) -> list[dict]:
    """FLEURS vi_vn test (857 utterances, one row group, ~0.7 GB)."""
    return _load_clean_parquet("fleurs", FLEURS_REPO, "parquet-data/vi_vn/test-00000-of-00001.parquet",
                               ["id", "raw_transcription", "num_samples"], candidates_fleurs, n, seed, out_dir)


def load_techtest(n: int, seed: int, out_dir: Path) -> list[dict]:
    """vi-asr-tech-test (508 utterances, MP3, ~10 MB); callers pass n >= 508 to take all."""
    return _load_clean_parquet("techtest", TECH_REPO, "data/test-00000-of-00001.parquet",
                               ["id", "text", "duration"], candidates_tech, n, seed, out_dir)


# ---------- degraded variants and no-speech clips ----------

def make_degraded(rows: list[dict], out_dir: Path, noise_dir: Path) -> None:
    for r in rows:
        clean = out_dir / wav_path(r["set"], r["id"], "clean", Path("."))
        speech = read_wav(clean)
        noise = read_wav(noise_dir / f"{r['noise_id']}.wav")
        mixed = mix_at_snr(speech, noise, r["snr_db"], r["noise_offset"])
        noisy = out_dir / wav_path(r["set"], r["id"], "noisy", Path("."))
        noisy.parent.mkdir(parents=True, exist_ok=True)
        sf.write(noisy, mixed, SR, subtype="PCM_16")
        make_badmic(clean, out_dir / wav_path(r["set"], r["id"], "badmic", Path(".")))


def make_nonspeech(noise_names: list[str], seed: int, out_dir: Path, noise_dir: Path) -> list[dict]:
    """~40 no-speech clips of 5-20 s: 10 silence (5 digital zero, 5 hiss at -60 dBFS) + 30 MUSAN noise."""
    rng = random.Random(f"{seed}:nonspeech")
    rows = []
    dst_dir = out_dir / "nonspeech" / "clean"
    dst_dir.mkdir(parents=True, exist_ok=True)
    n_silence = N_NONSPEECH - NONSPEECH_NOISE_CLIPS
    for i in range(n_silence):
        dur = rng.uniform(5, 20)
        kind = "silence_digital" if i % 2 == 0 else "silence_hiss"
        x = np.zeros(int(dur * SR), dtype=np.float32)
        if kind == "silence_hiss":
            x = (np.random.default_rng(seed + i).normal(0, 10 ** (-60 / 20), len(x))).astype(np.float32)
        rid = f"nonspeech-{i:03d}"
        sf.write(dst_dir / f"{rid}.wav", x, SR, subtype="PCM_16")
        rows.append({"id": rid, "set": "nonspeech", "source_id": kind, "text": "",
                     "duration_s": round(len(x) / SR, 3), "kind": kind})
    used = 0
    for stem in noise_names:
        if used >= NONSPEECH_NOISE_CLIPS:
            break
        p = noise_dir / f"{stem}.wav"
        if not p.exists():
            continue
        audio = read_wav(p)
        if len(audio) < 5 * SR:  # some MUSAN files are very short, skip them
            continue
        dur = min(rng.uniform(5, 20), len(audio) / SR)
        start = int(rng.random() * (len(audio) - int(dur * SR)))
        clip = audio[start:start + int(dur * SR)]
        rid = f"nonspeech-{n_silence + used:03d}"
        sf.write(dst_dir / f"{rid}.wav", clip, SR, subtype="PCM_16")
        rows.append({"id": rid, "set": "nonspeech", "source_id": stem, "text": "",
                     "duration_s": round(len(clip) / SR, 3), "kind": "musan_noise"})
        used += 1
    return rows


def write_manifest(path: Path, rows: list[dict]) -> None:
    with open(path, "w", encoding="utf-8") as fh:
        for r in rows:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")


ID_FIELDS = ("id", "set", "source_id", "duration_s", "snr_db", "noise_id", "noise_offset", "kind")


def write_ids_manifest(path: Path, rows: list[dict]) -> None:
    """Ids-only manifest (no transcripts or term lists) that is safe to commit."""
    write_manifest(path, [{k: r[k] for k in ID_FIELDS if k in r} for r in rows])


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", type=Path, default=DATA_DIR)
    ap.add_argument("--n", type=int, default=N_PER_SET)
    ap.add_argument("--seed", type=int, default=SEED)
    ap.add_argument("--sets", default="vimedcss,gigaspeech2")
    args = ap.parse_args(argv)
    if shutil.which("ffmpeg") is None:
        sys.exit("ffmpeg is required in PATH")
    args.out.mkdir(parents=True, exist_ok=True)

    names = args.sets.split(",")
    clean_only = all(s in CLEAN_ONLY_SETS for s in names)  # no noise pool, degraded variants or no-speech clips
    mix_names, ns_names, noise_dir = [], [], args.out / "_noise"
    if not clean_only:
        mix_names, ns_names = load_noise_pool(args.out, args.seed)
    manifests: dict[str, list[dict]] = {}
    loaders = {"vimedcss": load_vimedcss, "gigaspeech2": load_gigaspeech2,
               "fleurs": load_fleurs, "techtest": load_techtest}
    n_per_set = {"fleurs": N_FLEURS, "techtest": 10**6}  # techtest: all 508 rows
    for s in names:
        sample = loaders[s](n_per_set.get(s, args.n), args.seed, args.out)
        if sample is None:
            continue
        if s in CLEAN_ONLY_SETS:
            rows = build_rows(s, sample, args.seed, noise_ids=None)
        else:
            rows = build_rows(s, sample, args.seed, noise_ids=mix_names)
            make_degraded(rows, args.out, noise_dir)
        manifests[s] = rows
        print(f"[{s}] {len(rows)} cau, {sum(r['duration_s'] for r in rows) / 60:.1f} phut")
    nonspeech = []
    if not clean_only:
        nonspeech = make_nonspeech(ns_names, args.seed, args.out, noise_dir)
        print(f"[nonspeech] {len(nonspeech)} clip")

    # Transcripts are never committed (ViMedCSS: verify rights; GigaSpeech 2: non-commercial terms).
    public = [r for s, rs in manifests.items() if s not in ("gigaspeech2", *CLEAN_ONLY_SETS) for r in rs]
    if public:  # `--sets gigaspeech2` alone must not overwrite the public manifest
        write_manifest(HERE / "manifest.jsonl", public + nonspeech)  # full text, local only
        write_ids_manifest(HERE / "manifest.ids.jsonl", public + nonspeech)  # committed
    for s in ("gigaspeech2", *CLEAN_ONLY_SETS):
        if s in manifests:
            write_manifest(HERE / f"manifest.{s}.jsonl", manifests[s])
            if s in CLEAN_ONLY_SETS:
                write_ids_manifest(HERE / f"manifest.ids.{s}.jsonl", manifests[s])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
