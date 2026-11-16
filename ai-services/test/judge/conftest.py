import os

import pytest


def pytest_configure(config):
    config.addinivalue_line("markers", "judge_docker: needs a running judge container (JUDGE_URL)")


def pytest_collection_modifyitems(config, items):
    if os.environ.get("JUDGE_URL"):
        return
    skip = pytest.mark.skip(reason="JUDGE_URL not set")
    for item in items:
        if item.get_closest_marker("judge_docker"):
            item.add_marker(skip)


@pytest.fixture(scope="session")
def judge_url() -> str:
    return os.environ["JUDGE_URL"].rstrip("/")


@pytest.fixture(scope="session")
def judge_client(judge_url):
    """Client của stack đang chạy (test `judge_docker`). Khoá đọc từ file (JUDGE_KEY_FILE, mặc định judge/.env.judge), không bao giờ in."""
    from pathlib import Path

    from judge.client import JudgeClient, load_key

    default = Path(__file__).resolve().parents[2] / "judge" / ".env.judge"
    return JudgeClient(judge_url, load_key(os.environ.get("JUDGE_KEY_FILE") or default))  # timeout theo từng yêu cầu
