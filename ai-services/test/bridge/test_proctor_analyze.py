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


def test_timeout_is_503_and_kills_child(http, monkeypatch):
    monkeypatch.setattr(bridge_router, "ANALYZE_TIMEOUT_S", 1.5)
    pool = bridge_router._POOL
    http.post(URL, json=body("ok"), headers=HEAD)  # start the child
    procs = list(pool._executor()._processes.values())
    t0 = time.monotonic()
    assert http.post(URL, json=body("slow"), headers=HEAD).status_code == 503
    assert time.monotonic() - t0 < 20
    for p in procs:
        p.join(5)
        assert not p.is_alive()  # the stuck child was terminated, not left running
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
    if not hasattr(os, "sched_getaffinity"):
        pytest.skip("no sched_setaffinity here")
    http.post(URL, json=body(), headers=HEAD)
    ex = bridge_router._POOL._executor()
    got = ex.submit(os.sched_getaffinity, 0).result(30)
    assert len(got) == min(2, len(os.sched_getaffinity(0)))
    d = http.post(URL, json=body(), headers=HEAD).json()["new_events"][0]["details"]
    assert d["affinity"] == len(got)


def test_pin_cpus_unit(monkeypatch):
    calls = []
    monkeypatch.setattr(os, "sched_getaffinity", lambda pid: {5, 3, 9, 1})
    monkeypatch.setattr(os, "sched_setaffinity", lambda pid, cpus: calls.append(set(cpus)))
    pool_mod.pin_cpus(2)
    assert calls == [{1, 3}]  # the first two allowed
    monkeypatch.delattr(os, "sched_setaffinity")
    pool_mod.pin_cpus(2)  # a platform without it: no error


def test_long_session_bounded(tmp_path):
    """20 minutes at 4 fps through analyze_session with fake detectors: decode + features + rules, in one pass.
    Bound (stated): under 150 s wall on this machine with the 2-thread limit (measured ~ a quarter of that)."""
    minutes = 20
    make_webm(tmp_path / "long.webm", [i * 0.25 for i in range(minutes * 60 * 4)], size=(160, 120))
    req = AnalyzeRequest(session_id="long", phase="interview", started_at=T0, ended_at=T0 + minutes * 60,
                         parts=[{"path": "long.webm", "started_at": T0, "ended_at": T0 + minutes * 60}])
    t0 = time.perf_counter()
    res = analyze_session(req, str(tmp_path), fake_models(), None)
    wall = time.perf_counter() - t0
    assert res.coverage.analyzed_s >= minutes * 60 - 2
    assert wall < 150, wall
