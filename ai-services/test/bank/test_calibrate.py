"""`calibrate`: chạy `ref_a` của gói kho trên máy chấm, cùng công thức `measure_time`. Judge là FakeJudge (thời gian mô phỏng theo nhãn)."""
import json
import re

import pytest

from bank import cli
from bank.calibrate import CalibrateError, calibrate
from bank.verify import runs, steps

from .fake_judge import HAS_NODE, FakeJudge

needs_node = pytest.mark.skipif(not HAS_NODE, reason="node is not installed (JavaScript fake)")

PY_REF = "def solution(a):\n    return sum(a)\n"
JS_REF = "function solution(a) { return a.reduce((x, y) => x + y, 0); }\n"
NO_RETRY = runs.BatchLimits(retry_delays_s=())  # test không chờ giữa các lần thử lại 503
SIGNATURE = {"name": "solution", "params": [{"name": "a", "type": "list[int]"}], "returns": "int"}


def item(group: str, n: int, a: list) -> dict:
    return {"id": f"{group}/{n:03d}", "inputs": [a], "expected": sum(a)}


def bank_problem(pid: str = "p-8001", large: "list[list] | None" = None, languages: tuple = ("python",), checker: "dict | None" = None, **over) -> dict:
    large = [[1, 2], [1, 2, 3]] if large is None else large
    tests = {
        "sample": [item("sample", 1, [1]), item("sample", 2, [2, 2])],
        "basic": [item("basic", n, [n, n]) for n in range(1, 6)],
        "edge": [item("edge", n, [n] * 3) for n in range(1, 9)],
        "large": [item("large", n, a) for n, a in enumerate(large, 1)],
    }
    p = {
        "id": pid, "version": 1, "signature": SIGNATURE, "memory_mb": 256, "languages": list(languages), "tests": tests,
        "checker": checker or {"type": "exact", "rel_tol": 1e-6, "abs_tol": 1e-6},
        "hidden": {"ref_code": {lang: {"python": PY_REF, "javascript": JS_REF}[lang] for lang in languages}},
    }  # fmt: skip
    p.update(over)
    return p


def write_bank(tmp_path, *problems: dict, version: str = "t1", build_id: "str | None" = "fake-judge"):
    """`build_id`: bản judge ghi trong gói lúc kiểm định (M8); mặc định trùng FakeJudge nên không cảnh báo. None = gói cũ không ghi."""
    bank = {"bank_version": version, "built_at": "2026-11-17T00:00:00Z", "judge_version": "1.0.0", "draft": False, "problems": list(problems), "quiz": []}
    if build_id is not None:
        bank["judge_build_id"] = build_id
    path = tmp_path / f"bank-{version}.json"
    path.write_text(json.dumps(bank), encoding="utf-8")
    return path


def fake(**time_ms) -> FakeJudge:
    judge = FakeJudge(time_ms={f"{k}": v for k, v in time_ms.items()}, record_requests=True)
    judge.labels[PY_REF] = "ref_a"
    judge.labels[JS_REF] = "ref_a"
    return judge


# ---------------------------------------------------------------------------------------------------------------- công thức

def test_calibrate_formula(tmp_path):
    """Trung vị mỗi test qua `reps` lần, max qua nhóm `large`, giới hạn = max(1000, ceil(3 × ref)). Số liệu báo theo từng bài và ngôn ngữ."""
    bank = write_bank(tmp_path, bank_problem("p-8001", large=[[1, 2], [1, 2, 3]]))
    judge = fake(ref_a=lambda inputs: 500 * len(inputs[0]))  # 1000 ms và 1500 ms → max 1500 → giới hạn 4500
    out = calibrate(bank, judge, reps=3)
    assert out["problems"] == [{"id": "p-8001", "version": 1, "language": "python", "ref_time_ms": 1500, "time_limit_ms": 4500}] and out["unsupported"] == []


@pytest.mark.parametrize(
    "spec, reps, expected",
    [
        ([100, 900, 200], 3, (200, 1000)),  # trung vị 200 (không phải max 900 hay trung bình 400); sàn 1000
        ([4000, 100, 5000], 3, (4000, 12000)),
        ([5000, 5001], 2, (5001, 15002)),  # trung vị 5000.5 → ref = ceil = 5001, giới hạn = ceil(3 × 5000.5) = 15002
        ([3], 3, (3, 1000)),
        ([6666], 1, (6666, 19998)),  # chưa quá 20 000
        ([20_000], 1, None),  # quá 20 000 ms → không hỗ trợ (xem test riêng)
    ],
)
def test_calibrate_formula_median_over_reps(tmp_path, spec, reps, expected):
    bank = write_bank(tmp_path, bank_problem(large=[[1, 2, 3]]))
    out = calibrate(bank, fake(ref_a=spec), reps=reps)
    if expected is None:
        assert out["problems"] == [] and len(out["unsupported"]) == 1
    else:
        assert [(p["ref_time_ms"], p["time_limit_ms"]) for p in out["problems"]] == [expected]


def test_calibrate_formula_is_the_one_of_measure_time():
    """Một chỗ duy nhất định nghĩa công thức: `steps.ref_and_limit`, dùng bởi cả `measure_time` và `calibrate`."""
    for slowest, want in [(0, (0, 1000)), (1, (1, 1000)), (333, (333, 1000)), (334, (334, 1002)), (0.4, (1, 1000)), (100.5, (101, 1000)), (5000.5, (5001, 15002)), (6666, (6666, 19998))]:
        assert steps.ref_and_limit(slowest) == want, slowest


def test_calibrate_runs_only_the_large_group_serially(tmp_path):
    """Chỉ nhóm `large`, `reps` lần, tuần tự (mỗi lần một request cho mọi test large); không chạy nhóm khác."""
    bank = write_bank(tmp_path, bank_problem("p-8001", large=[[1, 2], [3, 4], [5, 6]]), bank_problem("p-8002", large=[[7]]))
    judge = fake(ref_a=10)
    out = calibrate(bank, judge, reps=3)
    assert [c.tests for c in judge.calls] == [3, 3, 3, 1, 1, 1]  # p-8001 ba lần rồi p-8002 ba lần
    assert [p["id"] for p in out["problems"]] == ["p-8001", "p-8002"]
    sent = [t["inputs"] for c in judge.calls for t in c.request["tests"]]
    assert sent == [[[1, 2]], [[3, 4]], [[5, 6]]] * 3 + [[[7]]] * 3
    assert all("expected" not in t for c in judge.calls for t in c.request["tests"])  # đáp án không gửi: chỉ đo giờ
    assert {c.time_limit_ms for c in judge.calls} == {20_000} and {c.memory_mb for c in judge.calls} == {256}  # đo với hạn dư dả, như measure_time


def test_calibrate_default_reps_is_3(tmp_path):
    judge = fake(ref_a=10)
    calibrate(write_bank(tmp_path, bank_problem()), judge)
    assert len(judge.calls) == 3


def test_calibrate_output_shape(tmp_path):
    bank = write_bank(tmp_path, bank_problem(), version="2026.11")
    out = calibrate(bank, fake(ref_a=10), reps=2)
    assert set(out) == {"bank_version", "judge_version", "build_id", "verified_build_id", "build_id_warning", "host", "measured_at", "reps", "problems", "unsupported"}
    assert (out["bank_version"], out["judge_version"], out["build_id"], out["reps"]) == ("2026.11", "1.0.0", "fake-judge", 2)
    assert out["verified_build_id"] == "fake-judge" and out["build_id_warning"] is None
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", out["measured_at"])
    assert isinstance(out["host"], dict) and out["host"]["name"] and out["host"]["cpus"] >= 1
    assert json.loads(json.dumps(out)) == out


# ---------------------------------------------------------------------------------------------------------------- bản judge (M8)

def test_calibrate_warns_when_the_judge_build_differs_from_the_verification_build(tmp_path):
    bank = write_bank(tmp_path, bank_problem(), build_id="0123456789abcdef")
    out = calibrate(bank, fake(ref_a=10), reps=1)
    assert out["verified_build_id"] == "0123456789abcdef" and out["build_id"] == "fake-judge"
    assert "fake-judge" in out["build_id_warning"] and "0123456789abcdef" in out["build_id_warning"] and "verification" in out["build_id_warning"]
    assert len(out["problems"]) == 1  # chỉ cảnh báo: vẫn đo (cùng mã nguồn judge thì cùng build id; khác thì số đo vẫn là số của máy này)


def test_calibrate_warns_when_the_bank_does_not_record_a_build(tmp_path):
    out = calibrate(write_bank(tmp_path, bank_problem(), build_id=None), fake(ref_a=10), reps=1)
    assert out["verified_build_id"] is None and "does not record" in out["build_id_warning"]


# ---------------------------------------------------------------------------------------------------------------- không hỗ trợ / lỗi

def test_calibrate_marks_over_20000_unsupported_and_never_clamps(tmp_path):
    bank = write_bank(tmp_path, bank_problem("p-8001", large=[[1, 2, 3]]), bank_problem("p-8002", large=[[1]]))
    judge = fake(ref_a=lambda inputs: 6667 if len(inputs[0]) == 3 else 100)  # ceil(3 × 6667) = 20 001 > 20 000
    out = calibrate(bank, judge, reps=3)
    assert [p["id"] for p in out["problems"]] == ["p-8002"]  # p-8001 KHÔNG có dòng time_limit_ms 20 000 (không kẹp)
    (u,) = out["unsupported"]
    assert (u["id"], u["version"], u["language"], u["ref_time_ms"]) == ("p-8001", 1, "python", 6667)
    assert u["formula_limit_ms"] == 20_001 and "20000" in u["reason"].replace(" ", "")
    assert "20001" in json.dumps(out) and not any(p["time_limit_ms"] > 20_000 for p in out["problems"])


def test_calibrate_reports_a_reference_that_cannot_run_as_unsupported(tmp_path):
    wrong = "def solution(a):\n    return sum(a) + 1\n"
    crash = "def solution(a):\n    raise ValueError('x')\n"
    bank = write_bank(
        tmp_path, bank_problem("p-8001"), bank_problem("p-8002", hidden={"ref_code": {"python": wrong}}), bank_problem("p-8003", hidden={"ref_code": {"python": crash}}),
        bank_problem("p-8004", large=[[1, 2]]),
    )  # fmt: skip
    judge = fake(ref_a=lambda inputs: 25_000 if inputs[0] == [1, 2, 3] else 10)
    judge.labels[wrong] = judge.labels[crash] = "other"
    out = calibrate(bank, judge, reps=1)
    assert [p["id"] for p in out["problems"]] == ["p-8004"]
    reasons = {u["id"]: u["reason"] for u in out["unsupported"]}
    assert set(reasons) == {"p-8001", "p-8002", "p-8003"}
    assert "timeout" in reasons["p-8001"] and "large/002" in reasons["p-8001"]
    assert "wrong answer" in reasons["p-8002"] and "large/001" in reasons["p-8002"]
    assert "runtime_error" in reasons["p-8003"]
    assert all(u["ref_time_ms"] is None and u["formula_limit_ms"] is None for u in out["unsupported"])
    assert "sum(a)" not in json.dumps(out)  # chỉ mã bài / mã test: không có code


def test_calibrate_checks_the_answer_with_the_bank_checker(tmp_path):
    """Đáp án khác `expected` nhưng được checker của bài chấp nhận (float, dung sai) thì vẫn đo được."""
    ref = "def solution(a):\n    return sum(a) + 1e-9\n"
    p = bank_problem(hidden={"ref_code": {"python": ref}}, signature={**SIGNATURE, "returns": "float"}, checker={"type": "float", "rel_tol": 1e-6, "abs_tol": 1e-6})
    judge = fake(ref_a=10)
    judge.labels[ref] = "ref_a"
    assert [x["id"] for x in calibrate(write_bank(tmp_path, p), judge, reps=1)["problems"]] == ["p-8001"]


def test_calibrate_judge_failure_is_raised_not_recorded(tmp_path):
    from judge.client import JudgeError, JudgeUnavailable

    bank = write_bank(tmp_path, bank_problem())
    judge = fake(ref_a=10)
    judge.fail_always(JudgeUnavailable(503, "down"))
    with pytest.raises(runs.JudgeUnavailableFailure):
        calibrate(bank, judge, reps=1, limits=NO_RETRY)
    judge.fail_always(JudgeError(500, "boom"))
    with pytest.raises(runs.JudgeFailure):
        calibrate(bank, judge, reps=1, limits=NO_RETRY)


@pytest.mark.parametrize("bad", ["{", "[]", '{"problems": 3}', '{"bank_version": "x"}'])
def test_calibrate_rejects_a_malformed_bank(tmp_path, bad):
    path = tmp_path / "bank-x.json"
    path.write_text(bad, encoding="utf-8")
    with pytest.raises(CalibrateError):
        calibrate(path, fake(), reps=1)
    with pytest.raises(CalibrateError, match="not found"):
        calibrate(tmp_path / "missing.json", fake(), reps=1)


def test_calibrate_needs_reps_and_ref_code(tmp_path):
    bank = write_bank(tmp_path, bank_problem())
    for reps in (0, -1):
        with pytest.raises(ValueError):
            calibrate(bank, fake(), reps=reps)
    bad = write_bank(tmp_path, bank_problem(hidden={"ref_code": {}}), version="t2")
    with pytest.raises(CalibrateError, match="p-8001.*python"):
        calibrate(bad, fake(), reps=1)


@needs_node
def test_calibrate_measures_each_language_of_the_bank(tmp_path):
    bank = write_bank(tmp_path, bank_problem(languages=("python", "javascript"), large=[[1, 2]]))
    judge = fake(**{"ref_a:python": 100, "ref_a:javascript": 700})
    out = calibrate(bank, judge, reps=1)
    assert [(p["language"], p["ref_time_ms"], p["time_limit_ms"]) for p in out["problems"]] == [("python", 100, 1000), ("javascript", 700, 2100)]


def test_calibrate_only_bundle_languages(tmp_path):
    """Ngôn ngữ lấy từ `languages` của gói (kết quả kiểm định), không từ file ref nào đó có thừa."""
    p = bank_problem(languages=("python",))
    p["hidden"]["ref_code"]["javascript"] = JS_REF  # thừa
    judge = fake(ref_a=10)
    out = calibrate(write_bank(tmp_path, p), judge, reps=1)
    assert [x["language"] for x in out["problems"]] == ["python"] and {c.language for c in judge.calls} == {"python"}


# ---------------------------------------------------------------------------------------------------------------- gói thật (bài đồ chơi)

def test_calibrate_on_a_real_bundle_agrees_with_the_verification_timing(verified_env):
    from bank.build import build_bundle

    bundle = build_bundle(verified_env.problems_root, "t1", verified_env.problems_root.parent / "dist", allow_unreviewed=True, data_dir=verified_env.data_dir)
    report = json.loads((verified_env.dir / "report.json").read_text(encoding="utf-8"))
    judge = FakeJudge()
    judge.labels[(verified_env.dir / "refs" / "ref_a.py").read_text(encoding="utf-8")] = "ref_a"
    out = calibrate(bundle, judge, reps=3)
    (row,) = out["problems"]
    assert (row["id"], row["language"]) == ("p-9001", "python") and out["unsupported"] == []
    assert (row["ref_time_ms"], row["time_limit_ms"]) == (report["timing"]["ref_time_ms"]["python"], report["timing"]["time_limit_ms"]["python"])  # cùng thời gian mô phỏng → cùng số


# ---------------------------------------------------------------------------------------------------------------- CLI

class _FakeClient:
    judge = None
    seen: dict = {}

    def __init__(self, url, key):
        type(self).seen = {"url": url, "key": key}

    def __enter__(self):
        return type(self).judge

    def __exit__(self, *exc):
        return None


@pytest.fixture
def cli_run(tmp_path, monkeypatch):
    import judge.client

    key = tmp_path / "env.judge"
    key.write_text("JUDGE_KEY=super-secret-key\n", encoding="utf-8")
    _FakeClient.judge = fake(ref_a=lambda inputs: 7000 if inputs[0] == [9, 9, 9] else 50)
    monkeypatch.setattr(judge.client, "JudgeClient", _FakeClient)
    import bank.calibrate

    real = bank.calibrate.calibrate
    monkeypatch.setattr(bank.calibrate, "calibrate", lambda b, j, reps=3: real(b, j, reps, limits=NO_RETRY))  # CLI dùng cách thử lại thật; test không chờ

    def run(*extra, key_file=key):
        return cli.main(["--judge-key-file", str(key_file), "--judge-url", "http://judge.invalid:1", "calibrate", *extra])

    return run


def test_cli_calibrate_writes_the_result_and_prints_only_counts(cli_run, tmp_path, capsys):
    bank = write_bank(tmp_path, bank_problem("p-8001"), bank_problem("p-8002", large=[[9, 9, 9]]), version="t7")
    out = tmp_path / "limits.json"
    assert cli_run("--bank", str(bank), "--out", str(out)) == 3  # M5: có mục unsupported → 3, kết quả vẫn được ghi
    text = capsys.readouterr()
    result = json.loads(out.read_text(encoding="utf-8"))
    assert [p["id"] for p in result["problems"]] == ["p-8001"] and [u["id"] for u in result["unsupported"]] == ["p-8002"]
    assert "1 measured, 1 unsupported" in text.out and "p-8002" in text.out and text.err == ""
    assert _FakeClient.seen == {"url": "http://judge.invalid:1", "key": "super-secret-key"}
    assert "super-secret-key" not in text.out + text.err + out.read_text(encoding="utf-8") and "def solution" not in text.out + out.read_text(encoding="utf-8")
    assert not list(tmp_path.glob(".*.tmp"))


def test_cli_calibrate_prints_a_warning_when_the_judge_build_differs(cli_run, tmp_path, capsys):
    bank = write_bank(tmp_path, bank_problem(), build_id="0123456789abcdef")
    assert cli_run("--bank", str(bank)) == 0  # chỉ cảnh báo, không đổi mã thoát
    out = capsys.readouterr().out
    assert "warning:" in out and "0123456789abcdef" in out and "fake-judge" in out
    assert json.loads((tmp_path / "bank-t1.calibrate.json").read_text(encoding="utf-8"))["build_id_warning"]
    matching = write_bank(tmp_path, bank_problem(), version="same")
    assert cli_run("--bank", str(matching)) == 0 and "warning" not in capsys.readouterr().out


def test_cli_calibrate_exits_0_only_when_everything_was_measured(cli_run, tmp_path):
    ok = write_bank(tmp_path, bank_problem("p-8001"), bank_problem("p-8002"), version="ok")
    assert cli_run("--bank", str(ok)) == 0 and json.loads((tmp_path / "bank-ok.calibrate.json").read_text(encoding="utf-8"))["unsupported"] == []
    mixed = write_bank(tmp_path, bank_problem("p-8001"), bank_problem("p-8002", large=[[9, 9, 9]]), version="mixed")
    assert cli_run("--bank", str(mixed)) == 3
    result = json.loads((tmp_path / "bank-mixed.calibrate.json").read_text(encoding="utf-8"))
    assert [p["id"] for p in result["problems"]] == ["p-8001"] and [u["id"] for u in result["unsupported"]] == ["p-8002"]
    nothing = write_bank(tmp_path, bank_problem("p-8002", large=[[9, 9, 9]]), version="none")
    assert cli_run("--bank", str(nothing)) == 3 and json.loads((tmp_path / "bank-none.calibrate.json").read_text(encoding="utf-8"))["problems"] == []


def test_cli_calibrate_default_output_is_next_to_the_bank(cli_run, tmp_path):
    bank = write_bank(tmp_path, bank_problem(), version="1.0")
    assert cli_run("--bank", str(bank)) == 0
    assert json.loads((tmp_path / "bank-1.0.calibrate.json").read_text(encoding="utf-8"))["bank_version"] == "1.0"


def test_cli_calibrate_errors(cli_run, tmp_path, capsys):
    assert cli_run("--bank", str(tmp_path / "missing.json")) == 1
    assert capsys.readouterr().err.startswith("error: ")
    bank = write_bank(tmp_path, bank_problem())
    assert cli_run("--bank", str(bank), key_file=tmp_path / "no-key") == 2  # môi trường: không đọc được khoá
    err = capsys.readouterr().err
    assert err == f"error: cannot read the judge key file {tmp_path / 'no-key'}\n"
    from judge.client import JudgeUnavailable

    _FakeClient.judge.fail_always(JudgeUnavailable(503, "runner down"))
    assert cli_run("--bank", str(bank)) == 2
    err = capsys.readouterr().err
    assert err.count("\n") == 1 and err.startswith("error: ") and "unavailable" in err and not (tmp_path / "bank-t1.calibrate.json").exists()
