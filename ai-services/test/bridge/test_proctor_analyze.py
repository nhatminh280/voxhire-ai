"""Bridge /proctor/analyze: key, path rules, 200 / 204 / 503, the one-worker child process and the 20-minute bound."""
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import bridge_router
from app.config import settings
from app.proctor.video import pool as pool_mod
from app.proctor.video.analyze import AnalyzeRequest, analyze_session
from app.proctor.video.pool import AnalyzePool
from test.bridge import proctor_fakes
from test.proctor_video.clips import make_webm
from test.proctor_video.test_analyze import T0, fake_models

URL = "/api/v1/bridge/proctor/analyze"
HEAD = {"X-Service-Key": "k"}
FAKE = "test.bridge.proctor_fakes:fake_analyze"


def body(session_id="s1", parts=None, **kw):
    b = {"session_id": session_id, "phase": "oa", "started_at": T0, "ended_at": T0 + 60,
         "parts": [{"path": "a/p1.webm", "started_at": T0, "ended_at": T0 + 60}] if parts is None else parts,
         "browser_events": []}
    b.update(kw)
    return b


@pytest.fixture
def media(tmp_path, monkeypatch):
    (tmp_path / "a").mkdir()
    (tmp_path / "a" / "p1.webm").write_bytes(b"not a real video: the fake never opens it")
    monkeypatch.setattr(settings, "ai_bridge_key", "k")
    monkeypatch.setattr(settings, "proctor_media_root", str(tmp_path))
    return tmp_path


@pytest.fixture
def http(media, monkeypatch):
    pool = AnalyzePool(analyze_ref=FAKE)
    monkeypatch.setattr(bridge_router, "_POOL", pool)
    app = FastAPI()
    app.include_router(bridge_router.router)
    yield TestClient(app)
    pool.close()


def assert_dead(proc, within_s: float = 5.0) -> None:
    """The executor's manager thread reaps a killed child too; while it holds the exit status our waitpid gets ECHILD
    and is_alive() briefly reads True, so poll instead of a single join + check."""
    deadline = time.monotonic() + within_s
    while proc.is_alive() and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not proc.is_alive()


def test_key_required(http, monkeypatch):
    assert http.post(URL, json=body()).status_code == 401
    assert http.post(URL, json=body(), headers={"X-Service-Key": "wrong"}).status_code == 401
    monkeypatch.setattr(settings, "ai_bridge_key", "")
    assert http.post(URL, json=body(), headers=HEAD).status_code == 503


@pytest.mark.parametrize("bad", ["../secret.webm", "a/../../secret.webm", "/etc/passwd", "a\\..\\x.webm", "", "a/\0x"])
def test_path_traversal_rejected(http, media, bad):
    r = http.post(URL, json=body(parts=[{"path": "a/p1.webm", "started_at": T0, "ended_at": T0 + 30},
                                        {"path": bad, "started_at": T0 + 30, "ended_at": T0 + 60}]), headers=HEAD)
    assert r.status_code == 422, bad


def test_symlink_out_of_root_rejected(http, media, tmp_path_factory):
    outside = tmp_path_factory.mktemp("outside") / "x.webm"
    outside.write_bytes(b"x")
    (media / "a" / "link.webm").symlink_to(outside)
    r = http.post(URL, json=body(parts=[{"path": "a/link.webm", "started_at": T0, "ended_at": T0 + 60}]), headers=HEAD)
    assert r.status_code == 422


def test_204_no_files(http):
    assert http.post(URL, json=body(parts=[]), headers=HEAD).status_code == 204
    missing = [{"path": "a/none.webm", "started_at": T0, "ended_at": T0 + 60}]
    assert http.post(URL, json=body(parts=missing), headers=HEAD).status_code == 204


def test_media_root_not_set_is_503(http, monkeypatch):
    monkeypatch.setattr(settings, "proctor_media_root", "")
    assert http.post(URL, json=body(), headers=HEAD).status_code == 503


def test_200_with_fake_analyze(http, media):
    r = http.post(URL, json=body(), headers=HEAD)
    assert r.status_code == 200
    data = r.json()
    assert set(data) == {"new_events", "checks", "coverage", "timing"}
    d = data["new_events"][0]["details"]
    assert d["pid"] != os.getpid()  # ran in the child, not in the API process
    assert d["media_root"] == str(media)
    assert d["models"] is False and d["embedder"] is False  # the fake ref loads no models


@pytest.mark.parametrize("phase", ["oa", "interview", "screening"])
def test_every_proctored_phase_is_accepted(http, phase):
    assert http.post(URL, json=body(phase=phase), headers=HEAD).status_code == 200


def test_unknown_phase_is_422(http):
    assert http.post(URL, json=body(phase="coding"), headers=HEAD).status_code == 422


def test_bad_body_is_422(http):
    assert http.post(URL, json={"session_id": "s"}, headers=HEAD).status_code == 422


def test_child_failure_is_503_and_next_request_works(http):
    assert http.post(URL, json=body("boom"), headers=HEAD).status_code == 503
    assert http.post(URL, json=body("ok"), headers=HEAD).status_code == 200


def test_child_crash_is_503_and_next_request_works(http):
    first = http.post(URL, json=body("ok"), headers=HEAD).json()["new_events"][0]["details"]["pid"]
    assert http.post(URL, json=body("crash"), headers=HEAD).status_code == 503  # os._exit(1) in the child
    after = http.post(URL, json=body("ok"), headers=HEAD)
    assert after.status_code == 200
    assert after.json()["new_events"][0]["details"]["pid"] != first  # a fresh child


def _budget(monkeypatch, seconds):
    monkeypatch.setattr(bridge_router, "analyze_budget_s", lambda req: seconds)


def test_budget_scales_with_the_video():
    def r(video_s, budget_s=None):
        parts = [{"path": "a/p1.webm", "started_at": T0, "ended_at": T0 + video_s}]
        return AnalyzeRequest.model_validate(body(parts=parts, budget_s=budget_s))
    f = bridge_router.analyze_budget_s
    assert f(r(60)) == 300.0  # 120 + 0.35 x 60 = 141 -> the 300 s floor
    assert f(r(3600)) == 120 + 0.35 * 3600  # an hour of video: 1380 s
    assert f(r(4 * 3600)) == 2700.0  # the 45 min ceiling
    assert f(AnalyzeRequest.model_validate(body(parts=[]))) == 300.0
    # the backend sends the budget it computed (the same formula) so both sides agree; it is clamped the same way
    assert f(r(60, budget_s=1000.0)) == 1000.0
    assert f(r(60, budget_s=5.0)) == 300.0 and f(r(60, budget_s=1e9)) == 2700.0


def test_too_slow_is_503_and_kills_child(http, monkeypatch):
    _budget(monkeypatch, 4.0)
    # too_slow needs the lock with >= half the budget (2 s) left: a 2 s margin for a loaded CI host (0.9 is pinned by
    # test_too_slow_share_is_90_percent)
    monkeypatch.setattr(pool_mod, "TOO_SLOW_SHARE", 0.5)
    pool = bridge_router._POOL
    http.post(URL, json=body("ok"), headers=HEAD)  # start the child
    procs = list(pool._executor()._processes.values())
    t0 = time.monotonic()
    r = http.post(URL, json=body("slow"), headers=HEAD)
    # the worker was free (the whole budget left at the start): the analysis itself is too slow, a retry would not help
    assert r.status_code == 503 and r.json()["detail"] == "too_slow"
    assert time.monotonic() - t0 < 20
    for p in procs:
        assert_dead(p)  # the stuck child was terminated, not left running
    assert http.post(URL, json=body("ok"), headers=HEAD).status_code == 200


def test_two_requests_never_run_at_once(http):
    with ThreadPoolExecutor(4) as ex:
        rs = [f.result() for f in [ex.submit(http.post, URL, json=body(f"s{i}"), headers=HEAD) for i in range(4)]]
    assert all(r.status_code == 200 for r in rs)
    spans = sorted((r.json()["new_events"][0]["details"] for r in rs), key=lambda d: d["t0"])
    assert len({d["pid"] for d in spans}) == 1  # one worker process
    for a, b in zip(spans, spans[1:]):
        assert a["t1"] <= b["t0"]  # no overlap


def test_child_is_pinned_to_two_cpus(http):
    if not hasattr(os, "sched_getaffinity") or not os.path.isdir("/proc/self/task"):
        pytest.skip("no per-thread affinity here")
    http.post(URL, json=body(), headers=HEAD)  # the child exists and has run an analysis
    ex = bridge_router._POOL._executor()
    got = ex.submit(proctor_fakes.child_threads).result(30)
    want = min(2, len(os.sched_getaffinity(0)))
    assert len(got["affinities"]) > 1  # numpy / BLAS threads exist beside the main one
    assert set(got["affinities"]) == {want}, got["affinities"]  # EVERY thread, not only the main one
    assert set(got["env"].values()) == {"2"}
    d = http.post(URL, json=body(), headers=HEAD).json()["new_events"][0]["details"]
    assert d["affinity"] == want


def test_pick_cpus_one_per_physical_core():
    smt = {0: (0, 0), 1: (0, 0), 2: (0, 1), 3: (0, 1), 4: (0, 2)}.get  # (package, core): CPUs 0 and 1 share core 0
    assert pool_mod.pick_cpus({0, 1, 2, 3, 4}, 2, smt) == {0, 2}
    assert pool_mod.pick_cpus({0, 1, 3}, 2, smt) == {0, 3}
    assert pool_mod.pick_cpus({0, 1}, 2, smt) == {0, 1}  # only one core: its two threads, as before
    assert pool_mod.pick_cpus({2, 3, 4}, 3, smt) == {2, 3, 4}  # fill up with siblings when cores run out
    two_sockets = {0: (0, 0), 1: (1, 0)}.get  # the same core_id on two packages is two cores
    assert pool_mod.pick_cpus({0, 1}, 1, two_sockets) == {0}
    assert pool_mod.pick_cpus({0, 1, 2}, 2, {0: (0, 0), 2: (0, 0)}.get) == {0, 1}  # any CPU unknown: the first two


def test_pin_cpus_unit(monkeypatch):
    calls = []
    monkeypatch.setattr(os, "sched_getaffinity", lambda pid: {5, 3, 9, 1})
    monkeypatch.setattr(os, "sched_setaffinity", lambda pid, cpus: calls.append((pid, set(cpus))))
    real_listdir = os.listdir
    monkeypatch.setattr(os, "listdir", lambda p: ["11", "12", "13"] if p == "/proc/self/task" else real_listdir(p))
    monkeypatch.setattr(pool_mod, "_core_of", lambda cpu: None)  # topology unknown
    pool_mod.pin_cpus(2)
    assert calls == [(11, {1, 3}), (12, {1, 3}), (13, {1, 3})]  # the first two allowed, on every thread
    monkeypatch.delattr(os, "sched_setaffinity")
    pool_mod.pin_cpus(2)  # a platform without it: no error


def test_parent_blas_env_is_left_alone(monkeypatch):
    monkeypatch.setenv("OMP_NUM_THREADS", "7")
    monkeypatch.delenv("MKL_NUM_THREADS", raising=False)
    with pool_mod._child_env(2):
        assert os.environ["OMP_NUM_THREADS"] == "2" and os.environ["MKL_NUM_THREADS"] == "2"
    assert os.environ["OMP_NUM_THREADS"] == "7" and "MKL_NUM_THREADS" not in os.environ


def test_queued_request_gives_up_at_its_deadline_and_the_running_one_completes(http, monkeypatch):
    http.post(URL, json=body("warm"), headers=HEAD)  # the child is up: spawn time must not count
    box = {}
    first = threading.Thread(target=lambda: box.update(r=http.post(URL, json=body("hold"), headers=HEAD)))
    _budget(monkeypatch, 30.0)
    first.start()  # the "hold" analysis takes 3 s and has plenty of budget
    time.sleep(0.5)
    _budget(monkeypatch, 1.0)  # the queued one has only 1 s in all
    t0 = time.monotonic()
    queued = http.post(URL, json=body("ok"), headers=HEAD)
    waited = time.monotonic() - t0
    assert queued.status_code == 503 and 0.8 < waited < 2.0, waited
    assert queued.json()["detail"] == "busy"  # the backend retries "busy" later
    first.join(30)
    assert box["r"].status_code == 200  # the waiter never touched the running child
    assert http.post(URL, json=body("ok"), headers=HEAD).status_code == 200


def test_queued_request_that_then_overruns_is_timeout(http, monkeypatch):
    # m-new-1: the lock came with under 90 % of the budget left, so the queue ate the time: "timeout" (retried later)
    http.post(URL, json=body("warm"), headers=HEAD)
    box = {}
    first = threading.Thread(target=lambda: box.update(r=http.post(URL, json=body("hold"), headers=HEAD)))
    _budget(monkeypatch, 30.0)
    first.start()  # holds the worker for 3 s
    time.sleep(0.5)
    _budget(monkeypatch, 4.0)  # gets the lock after ~2.5 s, with ~1.5 s (under 90 %) left, then overruns
    r = http.post(URL, json=body("slow"), headers=HEAD)
    assert r.status_code == 503 and r.json()["detail"] == "timeout"
    first.join(30)
    assert box["r"].status_code == 200
    assert http.post(URL, json=body("ok"), headers=HEAD).status_code == 200


def test_too_slow_share_is_90_percent():
    assert pool_mod.TOO_SLOW_SHARE == 0.9


def _done_line(http, caplog, sid):
    caplog.set_level("INFO", logger="app.api.bridge_router")
    assert http.post(URL, json=body(sid), headers=HEAD).status_code == 200
    return next(r.getMessage() for r in caplog.records if "bridge proctor analyze: done" in r.getMessage())


def test_success_logs_wall_per_analyzed_minute(http, caplog):
    line = _done_line(http, caplog, "s-speed")
    assert "session=s-speed" in line and "wall_per_analyzed_min=" in line and "video_min=" in line
    assert "analyzed_s=" in line
    assert "a/p1.webm" not in line  # numbers and ids only, never paths


def test_speed_is_per_analyzed_minute_not_per_declared_minute(http, caplog):
    # N5: half the video unreadable: 30 s of work for 1 analysed minute is 30 s/min, not 15 s per declared minute
    line = _done_line(http, caplog, "s-half")
    assert "analyzed_s=60.0" in line and "video_min=2.0" in line and "wall_per_analyzed_min=30.0" in line


def test_speed_with_nothing_analyzed_does_not_divide_by_zero(http, caplog):
    line = _done_line(http, caplog, "s-none")
    assert "analyzed_s=0.0" in line and "wall_per_analyzed_min=0.0" in line


def test_close_analyze_pool(http):
    http.post(URL, json=body(), headers=HEAD)
    procs = list(bridge_router._POOL._executor()._processes.values())
    bridge_router.close_analyze_pool()
    assert bridge_router._POOL is None
    for p in procs:
        assert_dead(p)


def test_long_session_bounded(tmp_path):
    """20 minutes at 4 fps through analyze_session with fake detectors: decode + features + rules, in one pass.
    Bound (stated): under 30 s wall (measured ~3 s here). It says nothing about real MediaPipe cost."""
    minutes = 20
    make_webm(tmp_path / "long.webm", [i * 0.25 for i in range(minutes * 60 * 4)], size=(160, 120))
    req = AnalyzeRequest(session_id="long", phase="interview", started_at=T0, ended_at=T0 + minutes * 60,
                         parts=[{"path": "long.webm", "started_at": T0, "ended_at": T0 + minutes * 60}])
    t0 = time.perf_counter()
    res = analyze_session(req, str(tmp_path), fake_models(), None)
    wall = time.perf_counter() - t0
    assert res.coverage.analyzed_s >= minutes * 60 - 2
    assert wall < 30, wall
