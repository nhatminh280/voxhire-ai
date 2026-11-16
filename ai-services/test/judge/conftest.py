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
