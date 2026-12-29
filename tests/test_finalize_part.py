"""Merging a recording part (services.finalize_part, A8): an ffmpeg timeout or a disk error sends the part back to be
merged again (the idle sweep retries it), the third failure gives it up (`failed`), a merged part drops its raw chunks,
and the sweeper merges again a part left `processing` by a restart. Run from the repo root:
    python -m pytest -q tests/test_finalize_part.py
"""
import logging
import shutil
import subprocess
from datetime import timedelta

import pytest

from backend.app import services as sv
from backend.app.entities import PhaseSession, RecordingPart
from test_server_proctor import env  # noqa: F401 — the shared sqlite fixture

CHUNKS = (b"\x1aE\xdf\xa3aaaa", b"bbbbbb", b"cc")
REAL_RETENTION = sv.retention  # the fixture below replaces it with a no-op


@pytest.fixture(autouse=True)
def fin(monkeypatch):
    """Fresh merge marks for each test; no retention pass on the fixture's old dates."""
    monkeypatch.setattr(sv, "_FIN_ACTIVE", set(), raising=False)
    monkeypatch.setattr(sv, "_FIN_FAILS", {}, raising=False)
    monkeypatch.setattr(sv, "retention", lambda: None)


def _part(env, status="recording", last_chunk_ago=None):  # noqa: F811
    """A phase already graded (no other sweep step acts on it) with one part and its chunks on disk."""
    sid, ids = env.make(parts=((status, 0, 300),))
    rid = ids[0]
    with env.db_session() as d:
        d.get(PhaseSession, sid).status = "done"
        if last_chunk_ago is not None:
            d.get(RecordingPart, rid).last_chunk_at = sv.now() - timedelta(seconds=last_chunk_ago)
    cdir = env.media / sid / "rec" / rid
    cdir.mkdir(parents=True)
    for i, data in enumerate(CHUNKS):
        (cdir / f"{i:05d}.bin").write_bytes(data)
    return sid, rid


def _status(env, rid):  # noqa: F811
    with env.db_session() as d:
        return d.get(RecordingPart, rid).status


def _remux(cmd, **kw):
    """ffmpeg that works: the output is the input."""
    shutil.copy(cmd[cmd.index("-i") + 1], cmd[-1])
    return type("P", (), {"returncode": 0})()


def _failing(exc):
    calls = []

    def run(cmd, **kw):
        calls.append(cmd)
        out = cmd[-1]
        with open(out, "wb") as f:  # half a file, as a killed ffmpeg leaves it
            f.write(b"half")
        raise exc
    return run, calls


def test_timeout_returns_part_to_recording(env, monkeypatch):
    sid, rid = _part(env)
    run, calls = _failing(subprocess.TimeoutExpired("ffmpeg", 600))
    monkeypatch.setattr(sv.subprocess, "run", run)
    sv.finalize_part(rid)
    assert _status(env, rid) == "recording"  # the idle sweep merges it again
    rec = env.media / sid / "rec"
    assert not (rec / f"{rid}.raw.webm").exists()  # the half-written merge is gone
    assert not (rec / f"{rid}.webm").exists()
    assert sorted(p.name for p in (rec / rid).iterdir()) == ["00000.bin", "00001.bin", "00002.bin"]  # chunks kept
    assert sv._FIN_FAILS == {rid: 1}
    assert sv._FIN_ACTIVE == set()

    monkeypatch.setattr(sv.subprocess, "run", _remux)
    sv.sweep_once()  # the part is idle (its last chunk is old): merged again
    assert _status(env, rid) == "ready"
    assert (rec / f"{rid}.webm").read_bytes() == b"".join(CHUNKS)
    assert sv._FIN_FAILS == {}


def test_third_failure_marks_failed(env, monkeypatch, caplog):
    sid, rid = _part(env)
    run, calls = _failing(FileNotFoundError("ffmpeg"))
    monkeypatch.setattr(sv.subprocess, "run", run)
    sv.finalize_part(rid)
    assert _status(env, rid) == "recording"
    sv.sweep_once()
    assert (_status(env, rid), len(calls)) == ("recording", 2)
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger=sv.logger.name):
        sv.sweep_once()
    assert (_status(env, rid), len(calls)) == ("failed", 3)
    assert sv._FIN_FAILS == {} and sv._FIN_ACTIVE == set()
    assert [r.levelno for r in caplog.records if f"part {rid}" in r.getMessage()] == [logging.ERROR]
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger=sv.logger.name):
        sv.sweep_once()
        sv.sweep_once()
    assert len(calls) == 3  # given up: never merged again, and not logged at every sweep
    assert [r for r in caplog.records if f"part {rid}" in r.getMessage()] == []
    assert (env.media / sid / "rec" / rid).is_dir()  # its chunks stay until retention


def test_success_removes_chunk_dir(env, monkeypatch):
    sid, rid = _part(env)
    monkeypatch.setattr(sv.subprocess, "run", _remux)
    before = sv.session_media_bytes(sid)
    sv.finalize_part(rid)
    rec = env.media / sid / "rec"
    assert _status(env, rid) == "ready"
    assert not (rec / rid).exists()
    assert not (rec / f"{rid}.raw.webm").exists()
    assert (rec / f"{rid}.webm").read_bytes() == b"".join(CHUNKS)
    # the merged file still counts toward the session's quota: dropping the chunks never resets it
    assert sv.session_media_bytes(sid) == before == len(b"".join(CHUNKS))
    assert sv._FIN_ACTIVE == set()


def test_ffmpeg_error_keeps_the_plain_copy(env):
    sid, rid = _part(env)
    env.ffmpeg_ok = False  # ffmpeg ran and failed: the concatenation still plays from the start
    sv.finalize_part(rid)
    rec = env.media / sid / "rec"
    assert _status(env, rid) == "ready"
    assert (rec / f"{rid}.webm").read_bytes() == b"".join(CHUNKS)
    assert not (rec / rid).exists()


def test_stuck_processing_is_retried(env, monkeypatch):
    monkeypatch.setattr(sv.subprocess, "run", _remux)
    _, stuck = _part(env, "processing", last_chunk_ago=sv.PROCESSING_STUCK_S + 60)
    _, recent = _part(env, "processing", last_chunk_ago=60)  # a merge of this process may still be on it
    _, running = _part(env, "processing", last_chunk_ago=sv.PROCESSING_STUCK_S + 60)
    sv._FIN_ACTIVE.add(running)  # merging here now
    sv.sweep_once()
    assert _status(env, stuck) == "ready"
    assert _status(env, recent) == "processing"
    assert _status(env, running) == "processing"
    assert sv._FIN_ACTIVE == {running}  # an early return leaves the other merge's mark alone
    sv.finalize_part(running)  # a second start (the finish route, a sweep) while it merges: nothing done
    assert _status(env, running) == "processing"
    assert sv._FIN_ACTIVE == {running}


def test_unexpected_error_releases_the_mark_and_never_stops_the_sweep(env, monkeypatch, caplog):
    _, bad = _part(env, "processing", last_chunk_ago=sv.PROCESSING_STUCK_S + 60)
    _, good = _part(env, "processing", last_chunk_ago=sv.PROCESSING_STUCK_S + 60)
    later = []
    monkeypatch.setattr(sv, "restart_stuck_server_proctors", lambda: later.append("server_proctors"))

    def run(cmd, **kw):
        if bad in cmd[-1]:
            raise RuntimeError("boom")
        return _remux(cmd, **kw)

    monkeypatch.setattr(sv.subprocess, "run", run)
    with pytest.raises(RuntimeError):
        sv.finalize_part(bad)
    assert sv._FIN_ACTIVE == set()  # the mark never leaks: the sweeper can merge it again
    assert _status(env, bad) == "processing"
    with caplog.at_level(logging.ERROR, logger=sv.logger.name):
        sv.sweep_once()
    assert _status(env, good) == "ready"
    assert _status(env, bad) == "processing"
    assert later == ["server_proctors"]  # the steps after it still ran
    assert any(bad in r.getMessage() for r in caplog.records)


def test_failed_part_does_not_hold_the_server_check(env):
    sid, _ = env.make(parts=(("ready", 0, 150), ("failed", 150, 300)))
    sv.run_server_proctor(sid)
    assert env.sleeps == []  # a failed part is final: nothing to wait for
    assert len(env.bridge.calls) == 1


def test_retention_deletes_failed_parts(env):
    sid, rid = _part(env, "failed")
    with env.db_session() as d:
        d.get(RecordingPart, rid).started_at = sv.now() - timedelta(days=sv.config.RETENTION_DAYS + 1)
    REAL_RETENTION()
    assert _status(env, rid) == "deleted"
    assert not (env.media / sid / "rec" / rid).exists()


@pytest.mark.parametrize("head, fmt", [(b"\x1aE\xdf\xa3....", "matroska"), (b"\x00\x00\x00\x1cftypisom", "mov")])
def test_ffmpeg_is_told_the_format_and_reads_files_only(env, monkeypatch, head, fmt):
    sid, rid = _part(env)
    (env.media / sid / "rec" / rid / "00000.bin").write_bytes(head)
    calls = []
    monkeypatch.setattr(sv.subprocess, "run", lambda cmd, **kw: (calls.append(cmd), _remux(cmd))[1])
    sv.finalize_part(rid)
    cmd = calls[0][:calls[0].index("-i")]
    assert cmd[cmd.index("-f") + 1] == fmt
    assert cmd[cmd.index("-protocol_whitelist") + 1] == "file"
    assert _status(env, rid) == "ready"


def test_a_part_that_is_not_a_video_never_reaches_ffmpeg(env, monkeypatch):
    sid, rid = _part(env)
    (env.media / sid / "rec" / rid / "00000.bin").write_bytes(b"#EXTM3U\nhttp://postgres:5432/x\n")
    calls = []
    monkeypatch.setattr(sv.subprocess, "run", lambda cmd, **kw: calls.append(cmd))
    sv.finalize_part(rid)
    assert (calls, _status(env, rid)) == ([], "failed")
    assert not (env.media / sid / "rec" / f"{rid}.webm").exists()  # nothing for the server check to open either
