"""Compose của judge: các cờ cứng hoá của judge-runner không được mất, và runner không có healthcheck (một tiến trình `docker exec` dưới uid
10001 là dumpable: ứng viên cùng uid đọc được /proc/<pid>/{mem,environ,maps} của nó, và ghi được khi ptrace_scope = 0)."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

JUDGE = Path(__file__).resolve().parents[2] / "judge"
BASE = JUDGE / "compose.judge.yml"
OVERLAY = JUDGE / "compose.pipeline.yml"


class _Loader(yaml.SafeLoader):
    pass


_Loader.add_multi_constructor("!", lambda loader, suffix, node: loader.construct_sequence(node, deep=True))  # `!override` -> danh sách thường


def load(path: Path) -> dict:
    return yaml.load(path.read_text(encoding="utf-8"), Loader=_Loader)


def runner(doc: dict) -> dict:
    return doc["services"]["judge-runner"]


def assert_hardened(svc: dict) -> None:
    assert svc["network_mode"] == "none" and svc["ipc"] == "none" and svc["read_only"] is True
    assert svc["cap_drop"] == ["ALL"] and "cap_add" not in svc and not svc.get("privileged")
    assert "no-new-privileges:true" in svc["security_opt"]
    assert str(svc["user"]) == "10001:10000" and svc["pids_limit"] == 256
    assert svc["mem_limit"] == svc["memswap_limit"] == "2g"
    assert "env_file" not in svc and "ports" not in svc and "healthcheck" not in svc
    assert svc["restart"] == "unless-stopped"
    assert svc["volumes"] == ["judge-sock:/run/judge"]


def test_base_runner_is_hardened_and_has_no_healthcheck():
    svc = runner(load(BASE))
    assert_hardened(svc)
    assert svc["tmpfs"] == ["/work:rw,nosuid,size=512m,uid=10001,gid=10000,mode=0750"]  # không exec ở prod
    assert str(svc["cpus"]) == "2"


def test_pipeline_overlay_adds_parallel_workers_exec_and_no_healthcheck():
    ov = runner(load(OVERLAY))
    assert "healthcheck" not in ov
    assert ov["environment"] == {"JUDGE_WORKERS": "4", "JUDGE_ALLOW_PARALLEL": "1"}
    assert ov["tmpfs"] == ["/work:rw,exec,nosuid,size=512m,uid=10001,gid=10000,mode=0750"]
    assert str(ov["cpus"]) == "4"


@pytest.mark.skipif(shutil.which("docker") is None, reason="docker CLI not installed")
@pytest.mark.parametrize("files", [[BASE], [BASE, OVERLAY]], ids=["prod", "pipeline"])
def test_rendered_config_has_no_runner_healthcheck(files):
    cmd = ["docker", "compose", "-p", "voxhire-judge"]
    for f in files:
        cmd += ["-f", str(f)]
    out = subprocess.run([*cmd, "config", "--format", "json"], capture_output=True, text=True, timeout=60)
    if out.returncode != 0 and "unknown" in out.stderr:
        pytest.skip("docker compose plugin not available")
    assert out.returncode == 0, out.stderr[-500:]
    svc = json.loads(out.stdout)["services"]["judge-runner"]
    assert "healthcheck" not in svc and "env_file" not in svc
    assert svc["network_mode"] == "none" and svc["ipc"] == "none" and svc["read_only"] is True
    assert len(svc["tmpfs"]) == 1  # overlay thay thế /work, không cộng thêm một điểm mount thứ hai
