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


# ---- judge-api (Task 4) -----------------------------------------------------------------------------------------------------


def api(doc: dict) -> dict:
    return doc["services"]["judge-api"]


def test_base_api_is_hardened_and_only_published_on_loopback():
    svc = api(load(BASE))
    assert str(svc["user"]) == "10002:10000" and svc["read_only"] is True
    assert svc["cap_drop"] == ["ALL"] and "cap_add" not in svc and not svc.get("privileged")
    assert "no-new-privileges:true" in svc["security_opt"]
    assert svc["pids_limit"] == 128
    assert svc["mem_limit"] == svc["memswap_limit"] == "768m"
    assert svc["ports"] == ["127.0.0.1:8765:8000"]  # chỉ loopback; không có cổng nào khác
    assert svc["volumes"] == ["judge-sock:/run/judge"]
    assert svc["depends_on"] == {"judge-runner": {"condition": "service_started"}}  # runner không có healthcheck (xem README)
    assert svc["image"] == "voxhire-judge:runtime" and svc["pull_policy"] == "never"
    assert svc["restart"] == "unless-stopped"
    env = svc["environment"]
    assert env["JUDGE_API_CONCURRENCY"] == "1" and env.get("JUDGE_STDIN", "0") == "0"
    assert env["JUDGE_MAX_BODY_BYTES"] == "16777216"  # I2: 16 MiB ở prod
    assert not any("KEY" in k for k in env)  # khoá chỉ đến từ env_file, không nằm trong compose
    assert svc["env_file"] == [{"path": ".env.judge", "required": False}]  # thiếu file: app từ chối khởi động (up.sh cảnh báo)
    hc = " ".join(svc["healthcheck"]["test"])
    assert "/health" in hc and "127.0.0.1:8000" in hc
    cmd = svc["command"]
    assert cmd[:3] == ["python", "-m", "uvicorn"] and "judge.api.app:app_from_env" in cmd and "--factory" in cmd
    assert cmd[cmd.index("--host") + 1] == "0.0.0.0" and cmd[cmd.index("--port") + 1] == "8000" and "--no-access-log" in cmd
    assert "--workers" not in cmd or cmd[cmd.index("--workers") + 1] == "1"  # semaphore nằm trong tiến trình: một worker
    runner_svc = runner(load(BASE))
    assert "ports" not in runner_svc  # chỉ API được publish


def test_pipeline_overlay_turns_stdin_on_and_widens_api():
    ov = api(load(OVERLAY))
    assert ov["environment"]["JUDGE_STDIN"] == "1" and ov["environment"]["JUDGE_API_CONCURRENCY"] == "4"
    assert ov["environment"]["JUDGE_MAX_BODY_BYTES"] == "8388608"  # I2: 8 MiB (4 yêu cầu cùng lúc trong 1536m)
    assert ov["mem_limit"] == ov["memswap_limit"] == "1536m"
    assert ov["image"] == "voxhire-judge:pipeline"  # up.sh pipeline chỉ dựng ảnh pipeline
    assert "ports" not in ov and "healthcheck" not in ov and "env_file" not in ov


@pytest.mark.skipif(shutil.which("docker") is None, reason="docker CLI not installed")
@pytest.mark.parametrize(
    "files, stdin, conc, mem, body",
    [([BASE], None, "1", 768 * 1024 * 1024, "16777216"), ([BASE, OVERLAY], "1", "4", 1536 * 1024 * 1024, "8388608")],
    ids=["prod", "pipeline"],
)
def test_rendered_config_api(files, stdin, conc, mem, body):
    cmd = ["docker", "compose", "-p", "voxhire-judge"]
    for f in files:
        cmd += ["-f", str(f)]
    out = subprocess.run([*cmd, "config", "--format", "json"], capture_output=True, text=True, timeout=60)
    if out.returncode != 0 and "unknown" in out.stderr:
        pytest.skip("docker compose plugin not available")
    assert out.returncode == 0, out.stderr[-500:]
    svc = json.loads(out.stdout)["services"]
    a = svc["judge-api"]
    assert [(p["host_ip"], int(p["published"]), p["target"]) for p in a["ports"]] == [("127.0.0.1", 8765, 8000)]
    assert a["environment"].get("JUDGE_STDIN") == stdin and a["environment"]["JUDGE_API_CONCURRENCY"] == conc
    assert a["environment"]["JUDGE_MAX_BODY_BYTES"] == body
    assert int(a["mem_limit"]) == mem == int(a["memswap_limit"])
    assert a["depends_on"]["judge-runner"]["condition"] == "service_started"
    assert "healthcheck" not in svc["judge-runner"] and "ports" not in svc["judge-runner"]
