"""CPU cost of the extraction (decode + the three MediaPipe models) on the first seconds of one video. Numbers only.

Run from ai-services/ (real models need `ulimit -v 8000000`). `--cpus 0,1` pins THIS process to those cores before the
models are loaded (`os.sched_setaffinity`, the same thing as `taskset -c 0,1`; threads created later inherit it), which is
how the "at most 2 cores per session" limit can be kept; without it MediaPipe spreads over every core.

  (ulimit -v 8000000; .venv/bin/python -m evaluation.proctor_video.cpu_check --video <avi> --models <vision_model dir> \
      --seconds 120 --cpus 0,1 --label subject1 --out cpu.json)

The JSON holds the settings and the numbers (no file names, no frames).
"""
import argparse
import itertools
import json
import os
import sys
import time
from pathlib import Path
from typing import Sequence

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app.proctor.video.features import VisionModels, extract  # noqa: E402
from app.proctor.video.frames import iter_frames  # noqa: E402

COMMAND = ("python -m evaluation.proctor_video.cpu_check --video <avi> --models <vision_model dir> --seconds {seconds} "
           "--cpus {cpus} --label {label} --out <json>")


def measure(video: str, models: VisionModels, seconds: float, fps: float = 4.0, phone_every: int = 4) -> dict:
    """Extract features from the first `seconds` of the video and report the process CPU and wall time."""
    n = int(seconds * fps)
    wall0, cpu0 = time.perf_counter(), time.process_time()
    frames = sum(1 for _ in extract(itertools.islice(iter_frames(video, fps, 0.0), n), models, phone_every))
    wall, cpu = time.perf_counter() - wall0, time.process_time() - cpu0
    video_min = frames / fps / 60.0
    return {"frames": frames, "video_s": round(frames / fps, 1), "wall_s": round(wall, 2), "cpu_s": round(cpu, 2),
            "cores_used": round(cpu / wall, 2) if wall else None,
            "cpu_s_per_video_min": round(cpu / video_min, 2) if video_min else None,
            "wall_s_per_video_min": round(wall / video_min, 2) if video_min else None}


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--video", required=True)
    ap.add_argument("--models", required=True, type=Path)
    ap.add_argument("--seconds", type=float, default=120.0)
    ap.add_argument("--cpus", help="comma list of cores to pin to (default: no pinning)")
    ap.add_argument("--label", default="video", help="a name for the result, for example subject1")
    ap.add_argument("--out", type=Path)
    a = ap.parse_args(argv)
    if a.cpus:
        os.sched_setaffinity(0, {int(c) for c in a.cpus.split(",")})
    models = VisionModels.load(str(a.models), face_min_score=0.5)
    if models is None:
        print("no vision models", file=sys.stderr)
        return 1
    result = {"label": a.label, "date": time.strftime("%Y-%m-%d"), "seconds_asked": a.seconds,
              "cpus_pinned": a.cpus, "affinity_cores": len(os.sched_getaffinity(0)),
              "command": COMMAND.format(seconds=a.seconds, cpus=a.cpus or "(none)", label=a.label),
              **measure(a.video, models, a.seconds)}
    models.close()
    print(json.dumps(result, indent=1))
    if a.out:
        a.out.write_text(json.dumps(result, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
