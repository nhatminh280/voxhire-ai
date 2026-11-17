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


@pytest.fixture(scope="session")
def tiny_quiz_bank(tmp_path_factory):
    """Kho quiz nhỏ hợp lệ (1 câu) thay cho `bank/quiz` thật: kho thật đang được viết / sửa, test không được phụ thuộc vào trạng thái của nó."""
    import json

    root = tmp_path_factory.mktemp("quiz-bank")
    question = {
        "id": "q-0001", "version": 1, "area": "algorithms", "skill": "big-o", "difficulty": "easy", "level": "junior",
        "prompt": {"en": "Which bound describes a binary search over n sorted items?", "vi": "Cận nào mô tả tìm nhị phân trên n phần tử đã sắp xếp?"},
        "options": {"en": ["O(1)", "O(log n)", "O(n)", "O(n log n)"], "vi": ["O(1)", "O(log n)", "O(n)", "O(n log n)"]},
        "answer": "B", "explanation": {"en": "Each step halves the range.", "vi": "Mỗi bước chia đôi khoảng tìm."},
        "tags": ["complexity"], "est_seconds": 45, "source": {"kind": "original", "author": "test"},
    }  # fmt: skip
    (root / "algorithms.json").write_text(json.dumps({"area": "algorithms", "questions": [question]}), encoding="utf-8")
    return root


@pytest.fixture(autouse=True)
def _quiz_default_root_is_not_the_live_bank(monkeypatch, tiny_quiz_bank):
    """`export-team` / `quiz-check` không có --quiz-root thì đọc `quiz.default_root()`: trong test luôn là kho nhỏ ở trên."""
    import bank.quiz

    monkeypatch.setattr(bank.quiz, "default_root", lambda: tiny_quiz_bank)


@pytest.fixture
def toy_env(tmp_path):
    from .toy import copy_toy

    return copy_toy(tmp_path)


@pytest.fixture
def toy_ctx(toy_env):
    from .toy import make_ctx

    return make_ctx(toy_env)


# ---------------------------------------------------------------- bài đồ chơi đã kiểm định (Task 8: build / calibrate / report), dựng MỘT lần cho cả phiên test

def _verify_once(tmp_path_factory, name: str, prepare=None, stored_max_bytes: int = 10_000, **config):
    """Chép bài đồ chơi, kiểm định bằng FakeJudge, trả `ToyEnv`. `stored_max_bytes` nhỏ để test lớn của generator KHÔNG được lưu (build phải lấy ở built/ hoặc sinh lại)."""
    from bank.verify import pipeline

    from .test_pipeline import config as small_config
    from .test_pipeline import judge_for
    from .test_steps_2_6 import python_only
    from .toy import copy_toy

    env = copy_toy(tmp_path_factory.mktemp(name))
    if prepare is not None:
        prepare(env)
    else:
        python_only(env)
    report = pipeline.verify(env.dir, judge_for(env), env.data_dir, small_config(stored_max_bytes=stored_max_bytes, **config))
    assert report.status == "pass", report.fail_reasons
    return env


@pytest.fixture(scope="session")
def verified_toy(tmp_path_factory):
    """Bài đồ chơi (chỉ Python) đã kiểm định: pass, 30 test, 4 test large không được lưu (chỉ ở built/). KHÔNG sửa: dùng `verified_env` (bản chép)."""
    return _verify_once(tmp_path_factory, "verified_toy")


@pytest.fixture(scope="session")
def verified_targeted(tmp_path_factory):
    """Như `verified_toy` nhưng có test có mục tiêu: hai test sinh từ luồng stress (có `regen`, không được lưu) và một test sinh từ ca gốc (luôn được lưu)."""
    from .test_steps_2_6 import KADANE, add_wrong, orig_killer, python_only

    def prepare(env):
        python_only(env)
        add_wrong(env, "big_only.py", "# kind: overflow\n" + KADANE.format(tail="    if 1500 < len(a) < 2000:\n        best -= 1\n"))
        add_wrong(env, "rare.py", "# kind: misread\n" + KADANE.format(tail="    if len(a) == 6 and a[0] == a[5]:\n        best += 1\n"))
        orig_killer(env)

    return _verify_once(tmp_path_factory, "verified_targeted", prepare, stored_max_bytes=10, stress_small=600)


@pytest.fixture(scope="session")
def verified_multi(tmp_path_factory):
    """Bài nhiều đáp án với checker `custom` (checker.py), đã kiểm định."""
    import json

    from .test_pipeline import config as small_config
    from .test_pipeline import judge_for
    from .toy import copy_multi

    from bank.verify import pipeline

    env = copy_multi(tmp_path_factory.mktemp("verified_multi"))
    meta = json.loads((env.dir / "problem.json").read_text(encoding="utf-8"))
    meta["checker"] = {"type": "custom"}
    (env.dir / "problem.json").write_text(json.dumps(meta), encoding="utf-8")
    report = pipeline.verify(env.dir, judge_for(env), env.data_dir, small_config(min_wrong=5))
    assert report.status == "pass", report.fail_reasons
    return env


def _copy_env(source, tmp_path):
    import shutil

    from .toy import ToyEnv

    root, data = tmp_path / "problems", tmp_path / "data"
    shutil.copytree(source.problems_root, root, ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copytree(source.data_dir, data)
    return ToyEnv(root, data, name=source.name, pid=source.pid)


@pytest.fixture
def verified_env(verified_toy, tmp_path):
    return _copy_env(verified_toy, tmp_path)


@pytest.fixture
def targeted_env(verified_targeted, tmp_path):
    return _copy_env(verified_targeted, tmp_path)


@pytest.fixture
def multi_env(verified_multi, tmp_path):
    return _copy_env(verified_multi, tmp_path)
