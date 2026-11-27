"""PendingDeletes: the local file of AssemblyAI ids left to delete (ids only, one JSON line each), shared by worker
processes under an exclusive flock. Temp files only."""
import fcntl
import json
import multiprocessing
import os
import stat
import threading

import pytest

from app.infra.stt.pending_deletes import PendingDeletes


def _read(path) -> list[dict]:
    return [json.loads(line) for line in path.read_text().splitlines()]


def test_add_then_claim_round_trip(tmp_path):
    path = tmp_path / "sub" / "pending.jsonl"
    pd = PendingDeletes(path)
    assert pd.add(["a1", "b2", "a1"]) == 2  # the folder is created, an id once
    assert _read(path) == [{"id": "a1"}, {"id": "b2"}]  # the id, nothing else
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    pd.add(["c3"])
    assert pd.claim() == ["a1", "b2", "c3"]
    assert path.read_text() == ""  # claimed: out of the file
    assert pd.claim() == []


def test_claim_limit_leaves_the_rest(tmp_path):
    pd = PendingDeletes(tmp_path / "p.jsonl")
    pd.add([f"t{i}" for i in range(5)])
    assert pd.claim(limit=2) == ["t0", "t1"]
    assert pd.claim() == ["t2", "t3", "t4"]


def test_no_file_is_nothing_and_is_not_created(tmp_path):
    path = tmp_path / "none.jsonl"
    assert PendingDeletes(path).claim() == []
    assert not path.exists()
    assert PendingDeletes(path).add([]) == 0 and not path.exists()


def test_only_valid_ids_are_written_or_read_back(tmp_path):
    path = tmp_path / "p.jsonl"
    pd = PendingDeletes(path)
    assert pd.add(["ok_1", "../x", "", "a b", 7]) == 1
    with path.open("a") as fh:  # broken and foreign lines: dropped, never deleted
        fh.write("not json\n" + json.dumps({"id": "../../v2/other"}) + "\n" + json.dumps(["x"]) + "\n")
        fh.write(json.dumps({"id": "ok_2", "text": "never written by us"}) + "\n")
    assert pd.claim() == ["ok_1", "ok_2"]


def test_a_held_lock_fails_after_the_wait(tmp_path):
    path = tmp_path / "p.jsonl"
    PendingDeletes(path).add(["a1"])
    with open(path, "a") as other:  # another process holding it
        fcntl.flock(other.fileno(), fcntl.LOCK_EX)
        pd = PendingDeletes(path, lock_wait_s=0.05)
        with pytest.raises(TimeoutError):
            pd.add(["b2"])
        with pytest.raises(TimeoutError):
            pd.claim()
    assert PendingDeletes(path).claim() == ["a1"]  # nothing lost, nothing half-written


def test_concurrent_claims_and_adds_lose_nothing(tmp_path):
    """Threads with their own open file (flock excludes them as it does processes): every id added is claimed by
    exactly one claimer or is still in the file."""
    path = tmp_path / "p.jsonl"
    added = [f"id{n}" for n in range(200)]
    claimed: list[list[str]] = []
    barrier = threading.Barrier(8)

    def adder(k: int) -> None:
        barrier.wait()
        for n in range(k, 200, 4):
            PendingDeletes(path, lock_wait_s=5.0).add([added[n]])

    def claimer() -> None:
        barrier.wait()
        for _ in range(20):
            claimed.append(PendingDeletes(path, lock_wait_s=5.0).claim(limit=7))

    threads = [threading.Thread(target=adder, args=(k,)) for k in range(4)]
    threads += [threading.Thread(target=claimer) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    got = [i for batch in claimed for i in batch] + PendingDeletes(path).claim(limit=1000)
    assert sorted(got) == sorted(added)  # none lost, none twice


def _claim_in_process(path: str, out) -> None:  # noqa: ANN001 (multiprocessing queue)
    out.put(PendingDeletes(path, lock_wait_s=5.0).claim(limit=1000))


def test_two_processes_claiming_at_once_split_the_ids(tmp_path):
    path = tmp_path / "p.jsonl"
    ids = [f"p{n}" for n in range(300)]
    PendingDeletes(path).add(ids)
    ctx = multiprocessing.get_context("fork")
    out = ctx.Queue()
    procs = [ctx.Process(target=_claim_in_process, args=(str(path), out)) for _ in range(2)]
    for p in procs:
        p.start()
    got = [out.get(timeout=20), out.get(timeout=20)]
    for p in procs:
        p.join(20)
    assert sorted(got[0] + got[1]) == sorted(ids)
    assert not set(got[0]) & set(got[1])
