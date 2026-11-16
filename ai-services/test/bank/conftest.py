import os

import pytest

import bank.sources.codecontests  # noqa: F401  (pyarrow: đặt biến môi trường của nó TRƯỚC mọi thứ khác)


def pytest_configure(config):
    config.addinivalue_line("markers", "judge_docker: needs a running judge container (JUDGE_URL)")


def pytest_collection_modifyitems(config, items):
    if os.environ.get("JUDGE_URL"):
        return
    skip = pytest.mark.skip(reason="JUDGE_URL not set")
    for item in items:
        if item.get_closest_marker("judge_docker"):
            item.add_marker(skip)


@pytest.fixture
def toy_env(tmp_path):
    from .toy import copy_toy

    return copy_toy(tmp_path)


@pytest.fixture
def toy_ctx(toy_env):
    from .toy import make_ctx

    return make_ctx(toy_env)
