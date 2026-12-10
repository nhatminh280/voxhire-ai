"""Speech detection on the OEP `.wav` files, alone and added to the video system (cach 2 of the 04/12 handoff). Counts only.

Only 5 of the 24 OEP subjects have a `.wav` (1, 2, 3 actors; 10, 11 real students; 8 kHz mono): every number here is for
those 5 people, 93 labelled intervals. It says whether audio helps; it cannot give a tight estimate.

Pipeline = the server's (`app/proctor/video/audio.py`): the file is decoded and resampled to 16 kHz mono with PyAV, Silero VAD
scores every 32 ms window, `segments_from_scores` (hysteresis) makes speech segments, `group_speech` joins segments closer
than `speech_merge_s`, and a group with at least `speech_min_s` of speech is a `speech_during_oa` event. The Silero scores are
cached (derived numbers, not audio) so the grid costs nothing after the first run.

Steps:
  1. align:   wav length against the video length of the feature cache, the pts of the first audio frame, and a shift scan
              (hits of the events when moved by -10 ... +10 s: a peak at 0 says the two clocks agree).
  2. grid:    VAD threshold on x speech_min_s x speech_merge_s, scored alone (precision / recall / F1 by interval, recall by
              type, false marks per 10 honest minutes, chance by circular shifts).
  3. system:  the video system (today's rules, and optionally a configuration of `improve_cv`) with and without the audio
              events, the audio threshold chosen leave-one-subject-out: on the 4 other subjects, the most excess hits of the
              combined system with total false marks <= the video system's own rate on those subjects + `--extra-false`.

Run from ai-services/:

  .venv/bin/python -m evaluation.proctor_video.audio_eval --oep ~/datasets/oep --cache ~/datasets/oep-cache \
      --scores ~/datasets/oep-cache/audio [--system-config <improve_cv json> --cap 8.64] [--out <json>]
"""
import argparse
import itertools
import json
import sys
import time
import wave
from pathlib import Path
from statistics import median
from typing import Sequence

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app.proctor.video import audio  # noqa: E402
from evaluation.proctor_video import oep, system_eval  # noqa: E402
from evaluation.proctor_video.browser_eye import TOL_S, load_videos  # noqa: E402
from evaluation.proctor_video.metrics import ChanceInput, Event, _near, chance, score, shift_events  # noqa: E402

FRAME_S = audio.SILERO_WINDOW / audio.TARGET_RATE  # 0.032 s
VAD_ON = (0.3, 0.4, 0.5, 0.6, 0.7)
VAD_OFF_GAP = 0.15  # the product's gap between the on and off thresholds (0.5 / 0.35)
MIN_S = (1.0, 2.0, 3.0)
MERGE_S = (1.0, 3.0)
TODAY = (0.5, 2.0, 3.0)  # VideoRules: vad_on, speech_min_s, speech_merge_s
SHIFTS_S = (-300.0, -120.0, -60.0, -30.0, -10.0, 0.0, 10.0, 30.0, 60.0, 120.0, 300.0)
GAIN_TARGET = 0.25  # --gain: the 99.9th percentile of |sample| is scaled to this share of full scale (at most MAX_GAIN)
MAX_GAIN = 300.0
KIND = "speech_during_oa"


def grid() -> list[tuple[float, float, float]]:
    return list(itertools.product(VAD_ON, MIN_S, MERGE_S))


# ------------------------------------------------------------------ scores

def normalize_pcm(x: np.ndarray, target: float = GAIN_TARGET, max_gain: float = MAX_GAIN) -> tuple[np.ndarray, float]:
    """(int16 samples with the DC offset removed and scaled so the 99.9th percentile of |x| is `target` of full scale, the
    gain). The OEP wavs are 8-bit and very quiet (RMS about 1 of 128): Silero hears little in them. Browser Opus recordings
    are not like that, so this is an adaptation to OEP, not something the product would do."""
    y = x.astype(np.float64) - np.median(x)
    peak = float(np.percentile(np.abs(y), 99.9)) if len(y) else 0.0
    gain = min(max_gain, target * 32768.0 / max(peak, 1.0))
    return np.clip(y * gain, -32768, 32767).astype(np.int16), gain


def vad_scores(wav: Path, cache: Path | None = None, gain: bool = False) -> tuple[np.ndarray, float]:
    """(Silero speech probability per 32 ms window, pts offset of the first audio frame) of a wav; cached as .npz.
    `gain` normalises the level first (`normalize_pcm`)."""
    if cache and cache.is_file():
        z = np.load(cache)
        return z["scores"], float(z["offset"])
    s = audio.stream_pcm16k(str(wav))
    if s is None:
        raise ValueError(f"{wav.name}: no decodable audio")
    offset, chunks = s
    if gain:
        pcm, _ = normalize_pcm(np.concatenate(list(chunks)))
        chunks = (pcm[i:i + audio.TARGET_RATE] for i in range(0, len(pcm), audio.TARGET_RATE))
    session = audio._silero_session()
    if session is None:
        raise RuntimeError("Silero VAD is not available (the energy fallback is not what the product counts)")
    scores = audio.score_stream(chunks, audio._silero_scorer(session))
    if cache:
        cache.parent.mkdir(parents=True, exist_ok=True)
        np.savez_compressed(cache, scores=scores.astype(np.float32), offset=offset)
    return scores, offset


def audio_events(scores: np.ndarray, vad_on: float, min_s: float, merge_s: float, offset_s: float = 0.0) -> list[Event]:
    """`speech_during_oa` events of one recording (the server's rule: hysteresis segments, merged, >= min_s of speech)."""
    segs = audio.segments_from_scores(scores, FRAME_S, on=vad_on, off=vad_on - VAD_OFF_GAP, min_silence_s=0.55, min_speech_s=0.25)
    return [Event(KIND, offset_s + a, offset_s + b) for a, b, sp in audio.group_speech(segs, merge_s) if sp >= min_s - 1e-9]


# ------------------------------------------------------------------ data

class Subject:
    def __init__(self, video, wav: Path, scores: np.ndarray, offset: float, wav_s: float):
        self.video, self.wav, self.scores, self.offset, self.wav_s = video, wav, scores, offset, wav_s
        self.name, self.gt, self.honest, self.video_s = video.name, video.gt, video.honest, video.video_s
        self.n = oep.subject_number(video.name)


def wav_seconds(wav: Path) -> float:
    with wave.open(str(wav)) as f:
        return f.getnframes() / f.getframerate()


def load_subjects(oep_root: Path, cache: Path, scores_dir: Path, log=print, gain: bool = False) -> list[Subject]:
    videos = {v.name: v for v in load_videos(oep_root, cache)}
    out = []
    for d in oep.subject_dirs(oep_root):
        wavs = sorted(d.glob("*.wav"))
        if not wavs or d.name not in videos:
            continue
        t0 = time.time()
        sc, off = vad_scores(wavs[0], scores_dir / f"{d.name}.npz", gain)
        out.append(Subject(videos[d.name], wavs[0], sc, off, wav_seconds(wavs[0])))
        log(f"  {d.name}: {len(sc)} windows ({time.time() - t0:.0f} s)")
    return out


# ------------------------------------------------------------------ metrics

def counts(events: Sequence[Event], subj) -> dict:
    ic = system_eval.interval_counts(events, subj.gt)
    m = score(events, subj.gt, subj.honest, TOL_S)
    return {**{k: ic[k] for k in ("events", "hit_events", "hits", "intervals", "by_type")}, "false": m.false_events,
            "honest_s": m.honest_s}


def summarize(per: dict[str, Sequence[Event]], subjects: Sequence, chance_n: int = 200) -> dict:
    """P / R / F1 by interval, false per 10 honest minutes, recall by type and the chance level, pooled over `subjects`."""
    cs = [counts(per[s.name], s) for s in subjects]
    ev, he = sum(c["events"] for c in cs), sum(c["hit_events"] for c in cs)
    hi, iv = sum(c["hits"] for c in cs), sum(c["intervals"] for c in cs)
    fa, hs = sum(c["false"] for c in cs), sum(c["honest_s"] for c in cs)
    p, r = (he / ev if ev else None), (hi / iv if iv else None)
    by_type: dict[str, list[int]] = {}
    for c in cs:
        for k, (h, n) in c["by_type"].items():
            a = by_type.setdefault(k, [0, 0])
            a[0] += h
            a[1] += n
    out = {"events": ev, "hit_events": he, "hits": hi, "intervals": iv,
           "precision": None if p is None else round(p, 3), "recall": None if r is None else round(r, 3),
           "f1": round(2 * p * r / (p + r), 3) if p and r else None, "false": fa,
           "false_per_10min": round(fa / (hs / 600.0), 2) if hs else None,
           "recall_by_type": {k: {"hits": h, "total": n, "recall": round(h / n, 3)} for k, (h, n) in sorted(by_type.items())}}
    if chance_n:
        ch = chance([ChanceInput(per[s.name], s.gt, s.honest, s.video_s) for s in subjects], n=chance_n, tol_s=TOL_S)
        out["chance"] = {"median": ch.median, "excess": round(hi - ch.median, 1), "p_one_sided": round(ch.p, 3)}
    return out


# ------------------------------------------------------------------ steps

def _union(intervals: Sequence[tuple[float, float]], pad: float) -> list[tuple[float, float]]:
    out: list[list[float]] = []
    for a, b in sorted((a - pad, b + pad) for a, b in intervals):
        if out and a <= out[-1][1]:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return [(a, b) for a, b in out]


def inside_share(events: Sequence[Event], gt, tol_s: float = TOL_S) -> float | None:
    """Share of the events' total length that lies inside a labelled interval (widened by tol_s)."""
    spans = _union([(a, b) for a, b, _ in gt], tol_s)
    total = sum(e.end - e.start for e in events)
    inside = sum(max(0.0, min(e.end, b) - max(e.start, a)) for e in events for a, b in spans)
    return round(inside / total, 3) if total > 0 else None


def align_report(subjects: Sequence[Subject], cfg=TODAY) -> list[dict]:
    """Per subject: lengths, the first audio pts, and for SHIFTS_S (the events moved circularly) the intervals hit with
    tolerance 0 and the share of speech inside the labelled intervals. If the audio clock agrees with the video clock both
    peak at 0; a subject with no speech has nothing to say (None)."""
    rows = []
    for s in subjects:
        evs = audio_events(s.scores, *cfg, offset_s=s.offset)
        hits, share = {}, {}
        for d in SHIFTS_S:
            moved = shift_events(evs, s.video_s, d % s.video_s)
            hits[f"{d:+g}"] = sum(1 for a, b, _ in s.gt if any(_near(e, a, b, 0.0) for e in moved))
            share[f"{d:+g}"] = inside_share(moved, s.gt)
        rows.append({"subject": s.name, "wav_s": round(s.wav_s, 1), "vad_s": round(len(s.scores) * FRAME_S, 1),
                     "video_s": round(s.video_s, 1), "diff_s": round(s.wav_s - s.video_s, 1), "first_audio_pts_s": round(s.offset, 3),
                     "speech_events": len(evs), "speech_event_s": round(sum(e.end - e.start for e in evs), 1),
                     "labelled_s": round(sum(b - a for a, b, _ in s.gt), 1), "intervals": len(s.gt),
                     "hits_when_audio_moved_by_s (tolerance 0)": hits, "speech_inside_labelled_share_when_moved_by_s": share})
    return rows


def run_grid(subjects: Sequence[Subject], chance_n: int) -> dict:
    out = {}
    for cfg in grid():
        per = {s.name: audio_events(s.scores, *cfg, offset_s=s.offset) for s in subjects}
        out[f"on{cfg[0]:g}_min{cfg[1]:g}_merge{cfg[2]:g}"] = {"config": list(cfg), "today": cfg == TODAY,
                                                                 **summarize(per, subjects, chance_n)}
    return out


def _stats(video_sys: dict[str, Sequence[Event]], subjects: Sequence[Subject], cfg, chance_n: int) -> dict:
    per = {s.name: sorted(list(video_sys[s.name]) + (audio_events(s.scores, *cfg, offset_s=s.offset) if cfg else []),
                          key=lambda e: (e.start, e.kind)) for s in subjects}
    return summarize(per, subjects, chance_n)


def _excess(per: dict, subjects: Sequence[Subject], n: int = 50) -> tuple[float, float]:
    """(excess hits, false per 10 min) of events per subject, chance by `n` shifts (the same shifts for every call)."""
    import random
    hits, draws, fa, hs = 0, [0] * n, 0, 0.0
    for s in subjects:
        evs = per[s.name]
        m = score(evs, s.gt, s.honest, TOL_S)
        hits += sum(c.hits for c in m.per_type.values())
        fa += m.false_events
        hs += m.honest_s
        rnd = random.Random(f"1:{s.name}")
        lo, hi = (60.0, s.video_s - 60.0) if s.video_s > 120 else (0.0, s.video_s)
        for i in range(n):
            mm = score(shift_events(evs, s.video_s, rnd.uniform(lo, hi)), s.gt, s.honest, TOL_S)
            draws[i] += sum(c.hits for c in mm.per_type.values())
    return hits - median(draws), (fa / (hs / 600.0) if hs else 0.0)


def choose_audio(video_sys: dict, train: Sequence[Subject], extra_false: float):
    """The audio config with the most excess hits of the combined system on `train`, total false <= the video system's own
    rate there + extra_false (per 10 min). Ties: fewer false, then the product's config. None when the video system alone
    wins (no audio config gets above its excess within the cap)."""
    base_ex, base_fa = _excess({s.name: list(video_sys[s.name]) for s in train}, train)
    best, best_key = None, (base_ex, -base_fa, 0)
    for cfg in grid():
        per = {s.name: sorted(list(video_sys[s.name]) + audio_events(s.scores, *cfg, offset_s=s.offset), key=lambda e: (e.start, e.kind))
               for s in train}
        ex, fa = _excess(per, train)
        if fa > base_fa + extra_false + 1e-9:
            continue
        key = (ex, -fa, int(cfg == TODAY))
        if key > best_key:
            best, best_key = cfg, key
    return best


def loso(video_sys: dict, subjects: Sequence[Subject], extra_false: float, chance_n: int) -> dict:
    """Leave one subject out: choose the audio config on the others, apply it to the left-out one. Pooled = honest estimate."""
    oof, chosen = {}, {}
    for s in subjects:
        train = [x for x in subjects if x is not s]
        cfg = choose_audio(video_sys, train, extra_false)
        chosen[s.name] = list(cfg) if cfg else None
        oof[s.name] = sorted(list(video_sys[s.name]) + (audio_events(s.scores, *cfg, offset_s=s.offset) if cfg else []),
                             key=lambda e: (e.start, e.kind))
    return {"chosen": chosen, "result": summarize(oof, subjects, chance_n), "events": oof}


def run(subjects: Sequence[Subject], video_sys: dict[str, Sequence[Event]], extra_false: float, chance_n: int, label: str,
        boot_n: int = 2000) -> dict:
    out = {"video_system": label, "extra_false_allowed": extra_false,
           "without_audio": _stats(video_sys, subjects, None, chance_n),
           "with_audio_today_config": _stats(video_sys, subjects, TODAY, chance_n)}
    cv = loso(video_sys, subjects, extra_false, chance_n)
    out["with_audio_leave_one_out"] = {"chosen_per_left_out_subject": cv["chosen"], "result": cv["result"]}
    out["per_subject"] = {s.name: {"without": counts(list(video_sys[s.name]), s), "with": counts(cv["events"][s.name], s)} for s in subjects}
    from evaluation.proctor_video import improve_cv
    out["bootstrap_with_vs_without"] = improve_cv.bootstrap(
        {n: v["without"] for n, v in out["per_subject"].items()}, {n: v["with"] for n, v in out["per_subject"].items()},
        {s.name: oep.group_of(s.n) for s in subjects}, n=boot_n)
    return out


# ------------------------------------------------------------------ main

def _system_from_config(videos, path: Path, cap: str) -> dict[str, list[Event]]:
    """System events of the final configuration of an `improve_cv` run (the one chosen on all 24 subjects)."""
    from evaluation.proctor_video import improve_cv as ic
    res = json.loads(path.read_text())
    cfgd = res["caps"][cap]["final_config"]
    out = {}
    for v in videos:
        parts = {c: ic.option_events(c, ic.Opt(d["label"], tuple(d["params"]), off=d["off"]), v) for c, d in cfgd.items()}
        out[v.name] = ic.system_events(parts)
    return out


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--oep", type=Path, required=True)
    ap.add_argument("--cache", type=Path, required=True)
    ap.add_argument("--scores", type=Path, required=True, help="where the Silero scores are cached (outside the repo)")
    ap.add_argument("--system-config", type=Path, help="an improve_cv result json: also add audio to its final configuration")
    ap.add_argument("--gain", action="store_true", help="normalise the level of each wav first (OEP wavs are very quiet)")
    ap.add_argument("--cap", default="8.64")
    ap.add_argument("--extra-false", type=float, default=1.0)
    ap.add_argument("--chance-n", type=int, default=200)
    ap.add_argument("--boot-n", type=int, default=2000)
    ap.add_argument("--out", type=Path)
    a = ap.parse_args(argv)
    subjects = load_subjects(a.oep, a.cache, a.scores, gain=a.gain)
    print(f"{len(subjects)} subjects with audio: {[s.name for s in subjects]}")
    videos = [s.video for s in subjects]
    res = {"gain_normalised": a.gain, "subjects": [s.name for s in subjects], "intervals": sum(len(s.gt) for s in subjects), "align": align_report(subjects),
           "grid": run_grid(subjects, a.chance_n)}
    today_sys = {v.name: system_eval.detector_events(v)["system"] for v in videos}
    res["system_today"] = run(subjects, today_sys, a.extra_false, a.chance_n, "luật hiện tại (04/12)", a.boot_n)
    if a.system_config:
        res["system_tuned"] = run(subjects, _system_from_config(videos, a.system_config, a.cap), a.extra_false, a.chance_n,
                                  f"cấu hình cách 1 (cap {a.cap}, chọn trên 24 người)", a.boot_n)
    if a.out:
        a.out.parent.mkdir(parents=True, exist_ok=True)
        a.out.write_text(json.dumps(res, indent=1, ensure_ascii=False))
    for k, r in res["grid"].items():
        print(k, {x: r[x] for x in ("events", "precision", "recall", "f1", "false_per_10min")})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
