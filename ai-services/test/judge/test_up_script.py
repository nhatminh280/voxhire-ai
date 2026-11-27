"""scripts/up.sh: gọi đúng `docker compose -p voxhire-judge -f ...` cho cả prod / pipeline / down (docker giả ghi lại đối số)."""
import os
import subprocess
from pathlib import Path

import pytest

JUDGE = Path(__file__).resolve().parents[2] / "judge"
UP = JUDGE / "scripts" / "up.sh"
BASE = f"-f {JUDGE}/compose.judge.yml"
OVERLAY = f"-f {JUDGE}/compose.pipeline.yml"


@pytest.fixture
def fake_docker(tmp_path):
    log = tmp_path / "docker.log"
    exe = tmp_path / "docker"
    exe.write_text('#!/usr/bin/env bash\necho "$*" >> "$FAKE_DOCKER_LOG"\n')
    exe.chmod(0o755)
    env = {"PATH": f"{tmp_path}:/usr/bin:/bin", "FAKE_DOCKER_LOG": str(log)}

    def run(*args) -> "tuple[int, list[str]]":
        log.write_text("")
        r = subprocess.run([str(UP), *args], env=env, capture_output=True, text=True, timeout=60)
        return r.returncode, log.read_text().splitlines()

    return run


def test_down_always_names_project_and_files(fake_docker):
    rc, calls = fake_docker("down")
    assert rc == 0
    assert calls == [f"compose -p voxhire-judge {BASE} {OVERLAY} down"]


@pytest.mark.parametrize(
    "mode, target, files",
    [("prod", "runtime", BASE), ("pipeline", "pipeline", f"{BASE} {OVERLAY}")],
)
def test_up_builds_then_composes(fake_docker, mode, target, files):
    rc, calls = fake_docker(mode)
    assert rc == 0, calls
    assert calls[0].startswith(f"build --target {target} ")
    assert calls[-1] == f"compose -p voxhire-judge {files} up -d --no-build"
    assert len(calls) == 2


def test_up_rejects_unknown_mode(fake_docker):
    rc, calls = fake_docker("sideways")
    assert rc == 2 and calls == []
