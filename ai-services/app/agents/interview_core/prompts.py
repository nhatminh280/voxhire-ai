"""Nạp prompt Interview / guard theo phiên bản từ thư mục `prompt_files/`."""
from pathlib import Path

PROMPT_DIR = Path(__file__).resolve().parent / "prompt_files"

_PHASE_FILES = {"qa": "qa.txt", "code": "code.txt"}


def _version_dir(kind: str, version: str) -> Path:
    """Thư mục của một phiên bản; phiên bản lạ -> ValueError."""
    path = PROMPT_DIR / kind / version
    if (
        not version
        or "/" in version
        or "\\" in version
        or version.startswith(".")
        or not path.is_dir()
    ):
        raise ValueError(f"unknown {kind} prompt version: {version!r}")
    return path


def load_interview_prompt(version: str, phase: str) -> str:
    """`common.txt` + `qa.txt` hoặc `code.txt` của phiên bản."""
    if phase not in _PHASE_FILES:
        raise ValueError(f"unknown phase: {phase!r}")
    base = _version_dir("interview", version)
    parts = ("common.txt", _PHASE_FILES[phase])
    return "".join((base / name).read_text(encoding="utf-8") for name in parts)


def load_guard_prompt(version: str) -> str:
    """Prompt guard của phiên bản (`prompt_files/guard/<version>/system.txt`)."""
    base = _version_dir("guard", version)
    return (base / "system.txt").read_text(encoding="utf-8")
