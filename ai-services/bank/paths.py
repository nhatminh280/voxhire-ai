"""Đường dẫn của dây chuyền kho đề. Dữ liệu nguồn nằm NGOÀI repo (mặc định ~/datasets/voxhire-kho-de), không bao giờ commit."""
import os
from pathlib import Path

AI_SERVICES = Path(__file__).resolve().parents[1]
DEFAULT_JUDGE_URL = "http://127.0.0.1:8765"


def data_dir() -> Path:
    """`BANK_DATA_DIR` hoặc ~/datasets/voxhire-kho-de."""
    env = os.environ.get("BANK_DATA_DIR")
    return Path(env).expanduser() if env else Path.home() / "datasets" / "voxhire-kho-de"


def problems_root() -> Path:
    """Gói bài đã trích / kiểm định (commit): ai-services/bank/problems."""
    return AI_SERVICES / "bank" / "problems"


def dist_dir() -> Path:
    """Gói kho `bank-<version>.json` do `build` ghi (không commit): ai-services/bank/dist."""
    return AI_SERVICES / "bank" / "dist"


def report_path() -> Path:
    """Báo cáo tổng hợp `report` ghi (commit): ai-services/bank/BAO-CAO.md."""
    return AI_SERVICES / "bank" / "BAO-CAO.md"


def judge_key_file() -> Path:
    return AI_SERVICES / "judge" / ".env.judge"


def raw_dir(data: Path) -> Path:
    return Path(data) / "raw"


def work_dir(data: Path, problem_id: str) -> Path:
    return Path(data) / "work" / problem_id
