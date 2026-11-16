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


NEEDS_DOCKER = pytest.mark.skipif(
    shutil.which("docker") is None, reason="docker CLI not installed (these tests only run the read-only `docker compose config`)"
)
SECRET_ENV = "JUDGE_KEY"  # compose đọc nó từ judge/.env.judge (env_file) vào `environment` của judge-api: không bao giờ được nằm trong thứ test giữ / in ra


def _compose_cmd(files: list, no_env_resolution: bool) -> list:
    cmd = ["docker", "compose", "-p", "voxhire-judge"]
    for f in files:
        cmd += ["-f", str(f)]
    return [*cmd, "config", "--format", "json", *(["--no-env-resolution"] if no_env_resolution else [])]


def render_services(files: list) -> dict:
    """`docker compose config --format json` -> {tên dịch vụ: cấu hình}. Chỉ ĐỌC (không tạo gì). `--no-env-resolution` để Compose không nạp judge/.env.judge vào `environment`;
    Compose cũ không có cờ đó thì chạy lại không cờ. Dù thế nào, `JUDGE_KEY` bị bỏ khỏi mọi `environment` NGAY SAU `json.loads`, trước khi bất kỳ assert nào thấy dict
    (pytest in cả dict khi assert hỏng, và log CI giữ nó). Hỏng thì thông điệp chỉ chứa đuôi stderr, không bao giờ stdout."""
    out = subprocess.run(_compose_cmd(files, True), capture_output=True, text=True, timeout=60)
    if out.returncode != 0 and "unknown flag" in out.stderr:
        out = subprocess.run(_compose_cmd(files, False), capture_output=True, text=True, timeout=60)
    if out.returncode != 0 and "unknown" in out.stderr:
        pytest.skip("docker compose plugin not available")
    assert out.returncode == 0, out.stderr[-500:]
    services = json.loads(out.stdout)["services"]
    del out
    for svc in services.values():
        env = svc.get("environment")
        if isinstance(env, dict):
            env.pop(SECRET_ENV, None)
    return services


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


@NEEDS_DOCKER
@pytest.mark.parametrize("files", [[BASE], [BASE, OVERLAY]], ids=["prod", "pipeline"])
def test_rendered_config_has_no_runner_healthcheck(files):
    svc = render_services(files)["judge-runner"]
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


@NEEDS_DOCKER
@pytest.mark.parametrize(
    "files, stdin, conc, mem, body",
    [([BASE], None, "1", 768 * 1024 * 1024, "16777216"), ([BASE, OVERLAY], "1", "4", 1536 * 1024 * 1024, "8388608")],
    ids=["prod", "pipeline"],
)
def test_rendered_config_api(files, stdin, conc, mem, body):
    svc = render_services(files)
    a = svc["judge-api"]
    assert [(p["host_ip"], int(p["published"]), p["target"]) for p in a["ports"]] == [("127.0.0.1", 8765, 8000)]
    assert a["environment"].get("JUDGE_STDIN") == stdin and a["environment"]["JUDGE_API_CONCURRENCY"] == conc
    assert a["environment"]["JUDGE_MAX_BODY_BYTES"] == body
    assert int(a["mem_limit"]) == mem == int(a["memswap_limit"])
    assert a["depends_on"]["judge-runner"]["condition"] == "service_started"
    assert "healthcheck" not in svc["judge-runner"] and "ports" not in svc["judge-runner"]


# ---- render_services không để lộ khoá (I1 của review cuối) ---------------------------------------------------------------------

FAKE_KEY = "FAKE-KEY-NOT-A-SECRET"


def _fake_run(monkeypatch, replies: list) -> list:
    """Thay `subprocess.run` của module: trả lần lượt `replies` (returncode, stdout, stderr); ghi lại các lệnh đã gọi."""
    calls: list = []

    def run(cmd, **kw):
        calls.append(cmd)
        code, stdout, stderr = replies[len(calls) - 1]
        return subprocess.CompletedProcess(cmd, code, stdout, stderr)

    monkeypatch.setattr(subprocess, "run", run)
    return calls


def _config_with_key() -> str:
    return json.dumps({"services": {
        "judge-api": {"environment": {"JUDGE_KEY": FAKE_KEY, "JUDGE_STDIN": "1"}},
        "judge-runner": {"environment": {"JUDGE_WORKERS": "4"}},
        "other": {"image": "x"},
    }})  # fmt: skip


def test_render_services_never_returns_the_key(monkeypatch):
    calls = _fake_run(monkeypatch, [(0, _config_with_key(), "")])
    services = render_services([BASE])
    assert "--no-env-resolution" in calls[0] and calls[0][:4] == ["docker", "compose", "-p", "voxhire-judge"]
    assert FAKE_KEY not in json.dumps(services) and "JUDGE_KEY" not in json.dumps(services)
    assert services["judge-api"]["environment"] == {"JUDGE_STDIN": "1"} and services["judge-runner"]["environment"] == {"JUDGE_WORKERS": "4"}


def test_render_services_strips_the_key_on_an_old_compose_without_the_flag(monkeypatch):
    calls = _fake_run(monkeypatch, [(1, "", "unknown flag: --no-env-resolution"), (0, _config_with_key(), "")])
    services = render_services([BASE, OVERLAY])
    assert "--no-env-resolution" in calls[0] and "--no-env-resolution" not in calls[1]
    assert "JUDGE_KEY" not in json.dumps(services)


def test_render_services_failure_message_has_only_stderr_tail(monkeypatch):
    _fake_run(monkeypatch, [(1, _config_with_key(), "boom: invalid compose file")])
    with pytest.raises(AssertionError) as e:
        render_services([BASE])
    assert "boom" in str(e.value) and FAKE_KEY not in str(e.value)


def test_docker_tests_skip_with_a_clear_reason_when_the_cli_is_missing(tmp_path):
    """#14: không có docker CLI thì các test `docker compose config` skip với lý do rõ (không lỗi, không chạy gì)."""
    import sys

    root = Path(__file__).resolve().parents[2]
    env = {"PATH": str(tmp_path), "HOME": str(tmp_path), "PYTHONDONTWRITEBYTECODE": "1"}  # thư mục rỗng: không có `docker`
    out = subprocess.run(
        [sys.executable, "-m", "pytest", "test/judge/test_compose.py", "-k", "rendered_config", "-rs", "-q", "-p", "no:cacheprovider"],
        cwd=root, env=env, capture_output=True, text=True, timeout=120,
    )  # fmt: skip
    assert out.returncode == 0, out.stdout[-800:] + out.stderr[-300:]
    assert "4 skipped" in out.stdout and "docker CLI not installed" in out.stdout and "failed" not in out.stdout
