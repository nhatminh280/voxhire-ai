"""Fake `analyze_session` stand-ins that run INSIDE the spawned child of the proctor-analyze pool (so: importable by name)."""
import os
import time

from app.proctor.video.analyze import AnalyzeResult, Coverage, NewEvent, Timing


def _result(req, **details) -> AnalyzeResult:
    ev = NewEvent(kind="fake", start_ts=req.started_at, end_ts=req.ended_at, confidence=1.0, counted=False,
                  details=details, episode_id="srv:fake")
    return AnalyzeResult(new_events=[ev], checks=[], coverage=Coverage(video_s=1.0, analyzed_s=1.0),
                         timing=Timing(cpu_s=0.0, wall_s=0.0))


def fake_analyze(req, media_root, models, embedder, rules=None) -> AnalyzeResult:
    """`session_id` steers it: "crash" kills the process hard (like a MediaPipe abort), "slow" sleeps past the route
    timeout, "boom" raises, "s-half" / "s-none" return fixed coverage and timing, anything else answers after 0.3 s
    and says which process ran it and when."""
    if req.session_id == "crash":
        os._exit(1)
    if req.session_id == "slow":
        time.sleep(60)
    if req.session_id == "hold":
        time.sleep(3.0)
    if req.session_id == "boom":
        raise RuntimeError("fake failure")
    if req.session_id in ("s-half", "s-none"):  # 2 min of video, 1 min (or nothing) of it readable, 30 s of work
        return AnalyzeResult(new_events=[], checks=[], timing=Timing(cpu_s=0.0, wall_s=30.0),
                             coverage=Coverage(video_s=120.0, analyzed_s=60.0 if req.session_id == "s-half" else 0.0))
    t0 = time.time()
    time.sleep(0.3)
    return _result(req, pid=os.getpid(), t0=t0, t1=time.time(), models=models is not None, embedder=embedder is not None,
                   media_root=media_root, affinity=len(os.sched_getaffinity(0)))


def child_threads() -> dict:
    """Runs in the child: the affinity of EVERY thread, and the BLAS thread counts it was spawned with."""
    tids = [int(t) for t in os.listdir("/proc/self/task")]
    return {"affinities": [len(os.sched_getaffinity(t)) for t in tids],
            "env": {k: os.environ.get(k) for k in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS")}}
