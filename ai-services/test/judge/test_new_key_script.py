"""judge/scripts/new-key.sh: ghi JUDGE_KEY vào file (mode 600) mà không in ra, không ghi đè nếu chưa có --force."""
import os
import re
import stat
import subprocess
from pathlib import Path

JUDGE = Path(__file__).resolve().parents[2] / "judge"
SCRIPT = JUDGE / "scripts" / "new-key.sh"


def run(target: Path, *args):
    env = {"PATH": "/usr/bin:/bin", "JUDGE_KEY_FILE": str(target)}
    return subprocess.run([str(SCRIPT), *args], env=env, capture_output=True, text=True, timeout=30)


def read_key(p: Path) -> str:
    m = re.fullmatch(r"JUDGE_KEY=([0-9a-f]{64})\n", p.read_text())
    assert m, "file must be exactly JUDGE_KEY=<64 hex>"
    return m.group(1)


def test_writes_key_file_mode_600_without_printing_it(tmp_path):
    target = tmp_path / ".env.judge"
    r = run(target)
    assert r.returncode == 0, r.stderr
    key = read_key(target)
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    assert key not in r.stdout and key not in r.stderr and "JUDGE_KEY" not in r.stdout + r.stderr
    assert str(target) in r.stdout + r.stderr  # chỉ nói đã ghi ở đâu


def test_refuses_to_overwrite_unless_force(tmp_path):
    target = tmp_path / ".env.judge"
    assert run(target).returncode == 0
    first = read_key(target)
    r = run(target)
    assert r.returncode != 0 and read_key(target) == first
    assert first not in r.stdout + r.stderr
    r = run(target, "--force")
    assert r.returncode == 0
    second = read_key(target)
    assert second != first and second not in r.stdout + r.stderr and first not in r.stdout + r.stderr
    assert stat.S_IMODE(target.stat().st_mode) == 0o600


def test_force_keeps_mode_600_even_over_a_loose_file(tmp_path):
    target = tmp_path / ".env.judge"
    target.write_text("JUDGE_KEY=old\n")
    os.chmod(target, 0o644)
    assert run(target, "--force").returncode == 0
    assert stat.S_IMODE(target.stat().st_mode) == 0o600


def test_rejects_unknown_arguments_and_leaves_no_temp_files(tmp_path):
    target = tmp_path / ".env.judge"
    r = run(target, "--bogus")
    assert r.returncode == 2 and not target.exists()
    assert run(target).returncode == 0
    assert sorted(p.name for p in tmp_path.iterdir()) == [".env.judge"]


def test_key_file_and_its_temp_names_are_git_and_docker_ignored():
    # M6: mktemp tạo `.env.judge.XXXXXX` trong lúc ghi; nếu tiến trình chết giữa chừng, file tạm chứa khoá không được lọt vào git / ảnh
    for name in (".gitignore", ".dockerignore"):
        lines = (JUDGE / name).read_text().splitlines()
        assert ".env.judge*" in lines, name
    import fnmatch

    assert fnmatch.fnmatch(".env.judge.a1B2c3", ".env.judge*") and fnmatch.fnmatch(".env.judge", ".env.judge*")
    assert "! -name '.env.judge*'" in (JUDGE / "scripts" / "build.sh").read_text()
