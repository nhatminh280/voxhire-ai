"""CPU cost of the extraction (decode + the three vision models) on the first seconds of one video. Numbers only.

Run from ai-services/ (real models need `ulimit -v 8000000`). `--cpus 0,2` runs the measurement under `taskset -c 0,2`
(the tool re-runs itself under it): the whole process is pinned from its first instruction, which is how the "at most 2 cores
per session" limit can be kept; without it MediaPipe spreads over every core. `--in-process` pins from inside Python instead
(`pin_process`, every existing thread). That is equivalent ONLY when the BLAS thread pools are capped to the same number of cores
BEFORE numpy is imported: numpy's OpenBLAS pool is sized for every core at import time, and squeezed onto 2 cores it spins
(measured without the caps: 67 CPU s per video minute against 17.6 with taskset). `--in-process` therefore sets
OPENBLAS_NUM_THREADS, OMP_NUM_THREADS and MKL_NUM_THREADS to the number of pinned cores before the imports below (a value
already set from outside is kept) and records the values in the JSON (`blas_threads`). Docker's `cpuset: "0,2"` pins like
`taskset`; a CPU quota (`cpus: 2`) does not pin anything. Pick two CPUs on different physical cores (`lscpu -e=CPU,CORE`),
as the product does (`pool.pick_cpus`); 0,1 is often two hyper-threads of one core and measures much slower.

  (ulimit -v 8000000; .venv/bin/python -m evaluation.proctor_video.cpu_check --video <avi> --models <vision_model dir> \
      --seconds 120 --cpus 0,2 --label subject1 --out cpu.json)

The JSON holds the settings and the numbers (no file names, no frames).
"""
import os
import sys

BLAS_VARS = ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS")


def _cap_blas_before_numpy(argv: list[str]) -> None:
    """With --in-process, cap the BLAS pools to the number of pinned cores. Must run before numpy is imported (the pool is
    sized at import); a variable already set from outside is left alone."""
    if "--in-process" not in argv:
        return
    cpus = next((argv[i + 1] for i, x in enumerate(argv[:-1]) if x == "--cpus"), None)
    cpus = cpus or next((x.split("=", 1)[1] for x in argv if x.startswith("--cpus=")), None)
    if not cpus:
        return
    for var in BLAS_VARS:
        os.environ.setdefault(var, str(len(cpus.split(","))))


if __name__ == "__main__":
    _cap_blas_before_numpy(sys.argv[1:])

import argparse  # noqa: E402
import itertools  # noqa: E402
import json  # noqa: E402
import shutil  # noqa: E402
import time  # noqa: E402
from pathlib import Path  # noqa: E402
from typing import Sequence  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app.proctor.video.features import VisionModels, extract  # noqa: E402
from app.proctor.video.frames import iter_frames  # noqa: E402

COMMAND = ("python -m evaluation.proctor_video.cpu_check --video <avi> --models <vision_model dir> --seconds {seconds} "
           "--cpus {cpus}{extra} --label {label} --out <json>")


def pin_process(cpus: set[int]) -> None:
    """Pin every thread of this process, and so every thread created later, to `cpus`. `sched_setaffinity(0, ...)` alone
    pins only the calling thread: threads that already exist (the numpy/OpenBLAS pool is made at import time) keep all
    cores, which is not what `taskset` does."""
    for tid in os.listdir("/proc/self/task"):
        try:
            os.sched_setaffinity(int(tid), cpus)
        except (OSError, ValueError):  # a thread that has just ended
            pass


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
    ap.add_argument("--in-process", action="store_true", help="pin from inside Python instead of taskset (not equivalent)")
    ap.add_argument("--label", default="video", help="a name for the result, for example subject1")
    ap.add_argument("--out", type=Path)
    a = ap.parse_args(argv)
    method = "none"
    if a.cpus and a.in_process:
        pin_process({int(c) for c in a.cpus.split(",")})
        method = "in-process"
    elif a.cpus:
        wanted = {int(c) for c in a.cpus.split(",")}
        if os.sched_getaffinity(0) != wanted:
            taskset = shutil.which("taskset")
            if taskset is None:
                print("taskset not found: pinning from inside Python instead (not equivalent)", file=sys.stderr)
                pin_process(wanted)
                method = "in-process"
            else:
                os.execv(taskset, [taskset, "-c", a.cpus, sys.executable, "-m", "evaluation.proctor_video.cpu_check",
                                   *(argv if argv is not None else sys.argv[1:])])
        method = method if method != "none" else "taskset"
    models = VisionModels.load(str(a.models), face_min_score=0.5)
    if models is None:
        print("no vision models", file=sys.stderr)
        return 1
    result = {"label": a.label, "date": time.strftime("%Y-%m-%d"), "seconds_asked": a.seconds,
              "cpus_pinned": a.cpus, "pin_method": method, "blas_threads": {v: os.environ.get(v) for v in BLAS_VARS}, "affinity_cores": len(os.sched_getaffinity(0)),
              "command": COMMAND.format(seconds=a.seconds, cpus=a.cpus or "(none)", label=a.label,
                                         extra=" --in-process" if a.in_process else ""),
              **measure(a.video, models, a.seconds)}
    models.close()
    print(json.dumps(result, indent=1))
    if a.out:
        a.out.write_text(json.dumps(result, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
