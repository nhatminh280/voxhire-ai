"""`build_bundle`: gói kho `bank-<version>.json` từ các bài đã kiểm định (Task 8). Bài đồ chơi do `pipeline.verify` + FakeJudge kiểm định một lần (conftest)."""
import hashlib
import json
import re
import shutil

import pytest

from bank import cli
from bank.build import BuildError, approval_state, approve_problem, build_bundle, read_report, stale_files
from bank.package import load_problem
from bank.verify import pipeline
from judge.types import starter_code

from .fake_judge import HAS_NODE
from .test_pipeline import config, judge_for
from .toy import TOY_ID, ToyEnv

needs_node = pytest.mark.skipif(not HAS_NODE, reason="node is not installed (JavaScript fake)")

BY = "reviewer"
TOP_KEYS = {"bank_version", "built_at", "judge_version", "judge_build_id", "draft", "problems", "quiz"}
PROBLEM_KEYS = {
    "id", "version", "title", "statement", "constraints", "level", "difficulty", "topics", "signature", "starter_code", "examples", "tests", "checker", "ref_time_ms", "time_limit_ms",
    "memory_mb", "interviewer_notes", "source", "languages", "skills", "hidden", "judge_build_id",
}  # fmt: skip


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def edit_json(path, **changes):
    data = read_json(path)
    data.update(changes)
    path.write_text(json.dumps(data), encoding="utf-8")


def approve(env: ToyEnv) -> None:
    approve_problem(env.dir, BY)  # SAU kiểm định: ghi `approved` gắn với nội dung đã kiểm định; không được làm báo cáo cũ đi


def repin(env: ToyEnv, reapprove: bool = True) -> None:
    """Như một lần `verify` mới mà không chạy lại: ghim lại `package_files` và `tests_digest` của báo cáo vào đĩa hiện tại. `reapprove`: bài đã duyệt thì duyệt lại (như người duyệt chạy `approve` sau đó)."""
    manifest = env.dir / "tests" / "manifest.json"
    changes = {"package_files": pipeline.package_files(env.dir)}
    if manifest.is_file():
        changes["tests_digest"] = pipeline.manifest_digest(read_json(manifest))
    edit_json(env.dir / "report.json", **changes)
    if reapprove and read_json(env.dir / "problem.json").get("approved") is not None:
        approve(env)


def dist(env: ToyEnv):
    return env.problems_root.parent / "dist"


def build(env: ToyEnv, version: str = "t1", **kw) -> dict:
    path = build_bundle(env.problems_root, version, kw.pop("out_dir", dist(env)), data_dir=env.data_dir, **kw)
    assert path == dist(env) / f"bank-{version}.json"
    return read_json(path)


def clone(env: ToyEnv, name: str, pid: str) -> ToyEnv:
    """Chép một gói đã kiểm định thành bài khác (đổi mã bài ở problem.json, report.json, manifest và thư mục built/)."""
    shutil.copytree(env.dir, env.problems_root / name)
    new = ToyEnv(env.problems_root, env.data_dir, name=name, pid=pid)
    was_approved = read_json(new.dir / "problem.json").get("approved") is not None
    edit_json(new.dir / "problem.json", id=pid, approved=None)
    edit_json(new.dir / "tests" / "manifest.json", problem_id=pid)
    shutil.copytree(env.data_dir / "built" / env.pid, env.data_dir / "built" / pid)
    edit_json(new.dir / "report.json", problem_id=pid)
    repin(new)
    if was_approved:
        approve(new)  # bản chép là bài khác (nội dung khác): được duyệt riêng
    return new


# ---------------------------------------------------------------------------------------------------------------- trường hợp đồng

def test_bundle_has_contract_fields(verified_env):
    env = verified_env
    approve(env)
    bundle = build(env)
    report = read_json(env.dir / "report.json")
    meta = read_json(env.dir / "problem.json")
    assert set(bundle) == TOP_KEYS and bundle["bank_version"] == "t1" and bundle["judge_version"] == "1.0.0" and bundle["draft"] is False and bundle["quiz"] == []
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", bundle["built_at"])
    (p,) = bundle["problems"]
    assert set(p) == PROBLEM_KEYS
    assert (p["id"], p["version"], p["level"], p["difficulty"], p["topics"], p["skills"], p["memory_mb"]) == (TOY_ID, 1, "junior", "easy", ["dynamic-programming"], ["arrays", "kadane"], 256)
    assert p["title"] == meta["title"] and p["statement"] == meta["statement"] and p["interviewer_notes"] == meta["interviewer_notes"]  # vi + en
    assert p["constraints"] == meta["constraints"] == {"vi": "1 <= n <= 2000, |a[i]| <= 10^9.", "en": "1 <= n <= 2000, |a[i]| <= 10^9."} and "limits" not in p  # I1: ứng viên cần thấy ràng buộc
    assert p["signature"] == meta["signature"] and p["examples"] == meta["examples"] and p["source"] == meta["source"]
    assert p["languages"] == ["python"] and set(p["starter_code"]) == {"python"} and p["starter_code"]["python"] == starter_code(load_problem(env.dir).meta.signature, "python")
    assert p["ref_time_ms"] == report["timing"]["ref_time_ms"] and p["time_limit_ms"] == report["timing"]["time_limit_ms"] and set(p["ref_time_ms"]) == {"python"}  # máy kiểm định
    assert p["checker"] == {"type": "exact", "rel_tol": 1e-6, "abs_tol": 1e-6} and "code" not in p["checker"]  # code chỉ khi custom
    assert p["hidden"] == {"ref_code": {"python": (env.dir / "refs" / "ref_a.py").read_text(encoding="utf-8")}}
    assert "approved" not in p and "report" not in p and "provenance" not in p and "package_digest" not in json.dumps(bundle)

    assert set(p["tests"]) == {"sample", "basic", "edge", "large"} and {g: len(t) for g, t in p["tests"].items()} == report["tests"]
    built = env.data_dir / "built" / TOY_ID / "tests"
    for group, items in p["tests"].items():
        assert [t["id"] for t in items] == sorted(t["id"] for t in items) and all(set(t) == {"id", "inputs", "expected"} and t["id"].startswith(group + "/") for t in items)
        for t in items:  # nội dung đúng bản đã kiểm định (built/ ghi mọi test)
            on_disk = read_json(built / group / f"{t['id'].split('/')[1]}.json")
            assert (t["inputs"], t["expected"]) == (on_disk["inputs"], on_disk["expected"])
    assert [t["inputs"] for t in p["tests"]["sample"]] == [e["inputs"] for e in meta["examples"]] and [t["expected"] for t in p["tests"]["sample"]] == [e["output"] for e in meta["examples"]]


def test_bundle_checker_carries_code_only_for_custom(multi_env):
    bundle = build(multi_env, allow_unreviewed=True)
    (p,) = bundle["problems"]
    assert p["checker"]["type"] == "custom" and p["checker"]["code"] == (multi_env.dir / "checker.py").read_text(encoding="utf-8")
    assert set(p["checker"]) == {"type", "code", "rel_tol", "abs_tol"} and p["id"] == "p-9002"


@needs_node
def test_bundle_has_javascript_when_verification_kept_it(tmp_path_factory):
    from .toy import copy_toy

    env = copy_toy(tmp_path_factory.mktemp("js"))
    report = pipeline.verify(env.dir, judge_for(env), env.data_dir, config(stored_max_bytes=10_000))
    assert report.status == "pass" and report.languages == ["python", "javascript"]
    (p,) = build(env, allow_unreviewed=True)["problems"]
    sig = load_problem(env.dir).meta.signature
    assert p["languages"] == ["python", "javascript"] and p["starter_code"] == {"python": starter_code(sig, "python"), "javascript": starter_code(sig, "javascript")}
    assert set(p["ref_time_ms"]) == set(p["time_limit_ms"]) == {"python", "javascript"}
    assert p["hidden"]["ref_code"] == {"python": (env.dir / "refs" / "ref_a.py").read_text(encoding="utf-8"), "javascript": (env.dir / "refs" / "ref_a.js").read_text(encoding="utf-8")}


def test_bundle_takes_the_languages_of_the_report_not_of_problem_json(verified_env):
    """Kiểm định có thể bỏ javascript (không sửa problem.json): gói theo `report.languages`, mọi thứ theo ngôn ngữ chỉ có python."""
    env = verified_env
    edit_json(env.dir / "problem.json", languages=["python", "javascript"])  # như problem.json lúc kiểm định (refs/ref_a.js có trong gói)
    report = read_json(env.dir / "report.json")
    assert report["languages"] == ["python"] and (env.dir / "refs" / "ref_a.js").is_file()
    edit_json(env.dir / "report.json", languages_dropped={"javascript": "refs/ref_a.js: slow"})
    repin(env)
    approve(env)
    (p,) = build(env)["problems"]
    assert p["languages"] == ["python"] and set(p["starter_code"]) == set(p["ref_time_ms"]) == set(p["time_limit_ms"]) == set(p["hidden"]["ref_code"]) == {"python"}
    assert "javascript" not in json.dumps(p["starter_code"]) and "ref_a.js" not in json.dumps(p)


def test_bundle_orders_problems_by_id_and_tests_by_number(verified_env):
    env = verified_env
    approve(env)
    clone(env, "zz-first", "p-0042")
    clone(env, "aa-last", "p-9500")
    bundle = build(env)
    assert [p["id"] for p in bundle["problems"]] == ["p-0042", "p-9001", "p-9500"]
    ids = [t["id"] for t in bundle["problems"][1]["tests"]["large"]]
    assert ids == [f"large/{n:03d}" for n in range(1, len(ids) + 1)]


def test_bundle_is_deterministic_except_built_at_and_written_atomically(verified_env):
    approve(verified_env)
    first = build(verified_env)
    path = dist(verified_env) / "bank-t1.json"
    text = path.read_text(encoding="utf-8")
    second = build(verified_env)
    assert {**first, "built_at": ""} == {**second, "built_at": ""}
    assert text.replace(first["built_at"], "X", 1) == path.read_text(encoding="utf-8").replace(second["built_at"], "X", 1)
    assert [p.name for p in dist(verified_env).iterdir()] == ["bank-t1.json"]  # không sót file tạm


def test_bundle_write_failure_keeps_the_old_file(verified_env, monkeypatch):
    approve(verified_env)
    build(verified_env)
    path = dist(verified_env) / "bank-t1.json"
    old = path.read_bytes()

    def boom(*a, **k):
        raise OSError("disk full")

    monkeypatch.setattr(pipeline.os, "replace", boom)
    with pytest.raises(OSError):
        build(verified_env)
    assert path.read_bytes() == old and [p.name for p in dist(verified_env).iterdir()] == ["bank-t1.json"]


@pytest.mark.parametrize("version", ["", "../x", "a/b", "a b", ".hidden", "x" * 80])
def test_bundle_rejects_an_unsafe_version(verified_env, version):
    approve(verified_env)
    with pytest.raises(BuildError, match="version"):
        build_bundle(verified_env.problems_root, version, dist(verified_env), data_dir=verified_env.data_dir)
    assert not dist(verified_env).exists()


# ---------------------------------------------------------------------------------------------------------------- duyệt, trạng thái, bản cũ

def test_bundle_rejects_unapproved_unless_draft(verified_env):
    env = verified_env
    with pytest.raises(BuildError) as e:
        build(env)
    assert TOY_ID in str(e.value) and "approved" in str(e.value) and "--allow-unreviewed" in str(e.value) and not dist(env).exists()
    bundle = build(env, allow_unreviewed=True)
    assert bundle["draft"] is True and [p["id"] for p in bundle["problems"]] == [TOY_ID]
    approve(env)
    assert build(env)["draft"] is False
    assert build(env, allow_unreviewed=True)["draft"] is False  # cờ không biến gói đã duyệt hết thành bản nháp


def test_approval_does_not_make_the_report_stale(verified_env):
    """Người duyệt ghi `approved` vào problem.json sau kiểm định: `build` vẫn chạy, không cần kiểm định lại."""
    approve(verified_env)
    assert build(verified_env)["problems"]


def test_bundle_skips_failed_problems(verified_env, capsys):
    env = verified_env
    approve(env)
    failed = clone(env, "failed", "p-9003")
    edit_json(failed.dir / "report.json", status="fail", fail_reasons=["step5: kill rate 80.0% (8/10) is below 95%"])
    edit_json(failed.dir / "problem.json", statement={"vi": "đã sửa sau khi trượt", "en": "edited after failing"})  # báo cáo cũ nhưng trượt: bỏ qua chứ không báo lỗi
    unverified = clone(env, "unverified", "p-9004")
    (unverified.dir / "report.json").unlink()
    logged: list[str] = []
    path = build_bundle(env.problems_root, "t1", dist(env), data_dir=env.data_dir, log=logged.append)
    assert [p["id"] for p in read_json(path)["problems"]] == [TOY_ID]
    joined = "\n".join(logged)
    assert "p-9003" in joined and "fail" in joined and "p-9004" in joined and "report.json" in joined  # nói rõ bài nào bị bỏ và vì sao (mã bài, không có nội dung)
    assert "step5" in joined and "def " not in joined  # lý do trượt (mã bước, số đếm) có; không có code


def test_bundle_with_nothing_to_bundle_is_an_error(verified_env):
    edit_json(verified_env.dir / "report.json", status="fail", fail_reasons=["step3: x"])
    with pytest.raises(BuildError, match="no problem"):
        build(verified_env, allow_unreviewed=True)
    assert not dist(verified_env).exists()


@pytest.mark.parametrize("what", ["generator", "ref_a", "new_file", "problem_json", "lock"])
def test_bundle_rejects_a_stale_report(verified_env, what):
    """Gói đã đổi sau lần kiểm định (sha256 `package_files` lệch) → báo cáo cũ: lỗi nêu bài và file lệch."""
    env = verified_env
    approve(env)
    if what == "generator":
        (env.dir / "gen" / "generator.py").write_text((env.dir / "gen" / "generator.py").read_text(encoding="utf-8") + "\n# edited\n", encoding="utf-8")
    elif what == "ref_a":
        (env.dir / "refs" / "ref_a.py").write_text("def solution(a):\n    return 0\n", encoding="utf-8")
    elif what == "new_file":
        (env.dir / "wrong" / "extra.py").write_text("# kind: edge\n", encoding="utf-8")
    elif what == "problem_json":
        edit_json(env.dir / "problem.json", statement={"vi": "khác", "en": "different"})
    else:
        (env.dir / "source.lock.json").write_text((env.dir / "source.lock.json").read_text(encoding="utf-8") + " ", encoding="utf-8")
    with pytest.raises(BuildError) as e:
        build(env)
    rel = {"generator": "gen/generator.py", "ref_a": "refs/ref_a.py", "new_file": "wrong/extra.py", "problem_json": "problem.json", "lock": "source.lock.json"}[what]
    assert TOY_ID in str(e.value) and "stale" in str(e.value) and rel in str(e.value) and "verify" in str(e.value)


def test_bundle_rejects_a_report_of_another_version_or_problem(verified_env):
    approve(verified_env)
    edit_json(verified_env.dir / "report.json", version=2)
    with pytest.raises(BuildError, match="version"):
        build(verified_env)
    edit_json(verified_env.dir / "report.json", version=1, problem_id="p-0001")
    with pytest.raises(BuildError, match="p-0001"):
        build(verified_env)


def test_bundle_rejects_reports_from_different_judge_versions(verified_env):
    approve(verified_env)
    other = clone(verified_env, "other", "p-9003")
    report = read_json(other.dir / "report.json")
    edit_json(other.dir / "report.json", judge={**report["judge"], "version": "2.0.0"})
    with pytest.raises(BuildError, match="judge version"):
        build(verified_env)


def test_bundle_records_the_verification_build_id_per_problem_and_overall(verified_env):
    # M8: ref_time_ms / time_limit_ms là số đo của MỘT bản judge; `calibrate` trên máy chấm so bản của nó với bản này
    approve(verified_env)
    bundle = build(verified_env)
    report = read_json(verified_env.dir / "report.json")
    assert report["judge"]["build_id"] == "fake-judge"
    assert bundle["judge_build_id"] == "fake-judge" and [p["judge_build_id"] for p in bundle["problems"]] == ["fake-judge"]


def test_bundle_rejects_reports_from_different_judge_builds(verified_env):
    approve(verified_env)
    other = clone(verified_env, "other", "p-9003")
    report = read_json(other.dir / "report.json")
    edit_json(other.dir / "report.json", judge={**report["judge"], "build_id": "0123456789abcdef"})
    repin(other)
    with pytest.raises(BuildError, match=r"judge build.*p-9003 0123456789abcdef.*fake-judge|judge build.*fake-judge.*0123456789abcdef"):
        build(verified_env)
    assert not dist(verified_env).exists()


def test_bundle_reports_every_bad_problem_at_once(verified_env):
    approve(verified_env)
    other = clone(verified_env, "other", "p-9003")
    edit_json(other.dir / "problem.json", approved=None)
    (verified_env.dir / "gen" / "validator.py").write_text("# edited\n" + (verified_env.dir / "gen" / "validator.py").read_text(encoding="utf-8"), encoding="utf-8")
    with pytest.raises(BuildError) as e:
        build(verified_env)
    assert TOY_ID in str(e.value) and "p-9003" in str(e.value) and not dist(verified_env).exists()


# ---------------------------------------------------------------------------------------------------------------- test: lưu / sinh lại / hash

def test_bundle_rejects_hash_drift_of_a_stored_test(verified_env):
    env = verified_env
    approve(env)
    manifest = read_json(env.dir / "tests" / "manifest.json")
    entry = next(e for e in manifest["tests"] if e["id"] == "basic/001")
    assert entry["stored"]
    path = env.dir / "tests" / "basic" / "001.json"
    body = read_json(path)
    path.write_text(json.dumps({**body, "expected": "tampered"}, sort_keys=True, separators=(",", ":")), encoding="utf-8")
    with pytest.raises(BuildError) as e:
        build(env)
    assert TOY_ID in str(e.value) and "basic/001" in str(e.value) and "sha256" in str(e.value) and not dist(env).exists()


def test_bundle_rejects_a_missing_or_edited_stored_test_file(verified_env):
    env = verified_env
    approve(env)
    (env.dir / "tests" / "edge" / "001.json").unlink()
    with pytest.raises(BuildError, match="edge/001"):
        build(env)
    (env.dir / "tests" / "edge" / "001.json").write_text("{}", encoding="utf-8")
    with pytest.raises(BuildError, match="edge/001"):  # file có nhưng hash không khớp
        build(env)


def test_bundle_rejects_a_manifest_that_disagrees_with_the_report(verified_env):
    env = verified_env
    approve(env)
    manifest = read_json(env.dir / "tests" / "manifest.json")
    manifest["tests"] = [e for e in manifest["tests"] if e["id"] != "basic/010"]  # bỏ một test: số test không khớp report.tests
    (env.dir / "tests" / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(BuildError, match="stale.*tests/manifest.json"):  # M3: manifest đổi sau kiểm định
        build(env)
    repin(env)  # như kiểm định lại nhưng manifest vẫn thiếu một test so với `tests` của báo cáo
    with pytest.raises(BuildError, match="tests/manifest.json has"):
        build(env)
    (env.dir / "tests" / "manifest.json").unlink()
    with pytest.raises(BuildError, match="stale.*tests/manifest.json"):
        build(env)


def unstored(env) -> list[dict]:
    return [e for e in read_json(env.dir / "tests" / "manifest.json")["tests"] if not e["stored"]]


def cache_path(env, test_id: str):
    group, name = test_id.split("/")
    return env.data_dir / "built" / env.pid / "tests" / group / f"{name}.json"


def test_bundle_uses_the_cache_for_tests_not_stored_in_the_repo(verified_env):
    env = verified_env
    approve(env)
    big = unstored(env)
    assert {e["id"] for e in big} == {f"large/00{i}" for i in (1, 2, 3, 4)} and not (env.dir / "tests" / "large" / "001.json").exists()
    bundle = build(env)
    large = {t["id"]: t for t in bundle["problems"][0]["tests"]["large"]}
    for e in big:
        got = large[e["id"]]
        assert hashlib.sha256(pipeline.canonical_json(got["inputs"], got["expected"]).encode("utf-8")).hexdigest() == e["sha256"]  # đúng hash của manifest


def test_bundle_regenerates_generator_inputs_when_the_cache_is_corrupt(verified_env):
    """Cache hỏng phần `inputs` (hash không khớp): sinh lại input bằng generator + seed của nhóm, kiểm `inputs_sha256`, lấy `expected` từ cache, kiểm hash đầy đủ."""
    env = verified_env
    approve(env)
    clean = build(env)
    path = cache_path(env, "large/002")
    body = read_json(path)
    path.write_text(json.dumps({"inputs": [[0]], "expected": body["expected"]}, sort_keys=True, separators=(",", ":")), encoding="utf-8")
    again = build(env)
    assert {**again, "built_at": ""} == {**clean, "built_at": ""}


def test_bundle_regenerates_targeted_inputs_from_the_stress_stream(targeted_env):
    env = targeted_env
    approve(env)
    clean = build(env)
    regen = [e for e in unstored(env) if e.get("regen")]
    assert {e["regen"]["stream"] for e in regen} == {"stress-small", "stress-large"} and all(e["origin"] == "targeted" for e in regen)
    for e in regen:
        path = cache_path(env, e["id"])
        path.write_text(json.dumps({"inputs": [[1]], "expected": read_json(path)["expected"]}, sort_keys=True, separators=(",", ":")), encoding="utf-8")
    assert {**build(env), "built_at": ""} == {**clean, "built_at": ""}
    targeted_orig = [e for e in read_json(env.dir / "tests" / "manifest.json")["tests"] if e["covers"].startswith("targeted:orig:")]
    assert targeted_orig and all(e["stored"] and not e.get("regen") for e in targeted_orig)  # test từ ca gốc luôn được lưu trong gói bài


def test_bundle_rejects_regenerated_inputs_that_differ_from_the_manifest(verified_env):
    """Generator đổi mà `package_files` vẫn khớp (giả lập: sửa `inputs_sha256`): input sinh lại lệch hash → lỗi nêu mã test."""
    env = verified_env
    approve(env)
    manifest = read_json(env.dir / "tests" / "manifest.json")
    entry = next(e for e in manifest["tests"] if e["id"] == "large/002")
    entry["inputs_sha256"] = "0" * 64
    (env.dir / "tests" / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    repin(env)
    path = cache_path(env, "large/002")
    path.write_text(json.dumps({"inputs": [[0]], "expected": 1}, sort_keys=True, separators=(",", ":")), encoding="utf-8")  # buộc đi đường sinh lại
    with pytest.raises(BuildError) as e:
        build(env)
    assert "large/002" in str(e.value) and "inputs_sha256" in str(e.value)


def test_bundle_rejects_a_cache_whose_expected_drifted(verified_env):
    env = verified_env
    approve(env)
    path = cache_path(env, "large/001")
    body = read_json(path)
    path.write_text(json.dumps({**body, "expected": body["expected"] + 1}, sort_keys=True, separators=(",", ":")), encoding="utf-8")
    with pytest.raises(BuildError) as e:  # input sinh lại đúng, expected của cache sai → hash đầy đủ lệch
        build(env)
    assert "large/001" in str(e.value) and "sha256" in str(e.value) and "expected" in str(e.value)


def test_bundle_fails_clearly_when_the_cache_is_missing(verified_env):
    """`expected` chỉ có ở built/ (sinh lại cần chạy ref_a, việc của `verify`; `build` không có judge): thiếu cache → lỗi bảo chạy lại `verify`."""
    env = verified_env
    approve(env)
    shutil.rmtree(env.data_dir / "built")
    with pytest.raises(BuildError) as e:
        build(env)
    msg = str(e.value)
    assert TOY_ID in msg and "large/001" in msg and "verify" in msg and "built" in msg and not dist(env).exists()


def test_bundle_needs_inputs_sha256_to_regenerate(verified_env):
    env = verified_env
    approve(env)
    manifest = read_json(env.dir / "tests" / "manifest.json")
    for e in manifest["tests"]:
        e.pop("inputs_sha256")
    (env.dir / "tests" / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    repin(env)
    cache_path(env, "large/003").write_text("{}", encoding="utf-8")
    with pytest.raises(BuildError, match="inputs_sha256"):
        build(env)


# ---------------------------------------------------------------------------------------------------------------- M3: manifest ghim trong báo cáo

def test_the_report_pins_the_manifest(verified_env):
    report = read_json(verified_env.dir / "report.json")
    manifest = read_json(verified_env.dir / "tests" / "manifest.json")
    assert report["tests_digest"] == pipeline.manifest_digest(manifest) and re.fullmatch(r"[0-9a-f]{64}", report["tests_digest"])
    assert pipeline.manifest_digest(manifest) == pipeline.manifest_digest(json.loads(json.dumps(manifest, indent=3, sort_keys=True)))  # không phụ thuộc định dạng
    assert pipeline.manifest_digest(manifest) != pipeline.manifest_digest({**manifest, "version": 2})


def test_bundle_rejects_a_stored_test_edited_together_with_its_manifest_entry(verified_env):
    """M3 (probe của reviewer): sửa `expected` của test lưu VÀ sha256 / bytes trong manifest cho khớp: hash từng test vẫn khớp, nhưng manifest không còn là bản đã kiểm định."""
    env = verified_env
    approve(env)
    path = env.dir / "tests" / "basic" / "001.json"
    body = read_json(path)
    text = pipeline.canonical_json(body["inputs"], "forged")
    path.write_text(text, encoding="utf-8")
    manifest_path = env.dir / "tests" / "manifest.json"
    manifest = read_json(manifest_path)
    entry = next(e for e in manifest["tests"] if e["id"] == "basic/001")
    entry["sha256"], entry["bytes"] = hashlib.sha256(text.encode("utf-8")).hexdigest(), len(text.encode("utf-8"))
    manifest_path.write_text(json.dumps(manifest, indent=1), encoding="utf-8")
    with pytest.raises(BuildError) as e:
        build(env)
    assert TOY_ID in str(e.value) and "stale" in str(e.value) and "tests/manifest.json" in str(e.value) and "verify" in str(e.value) and not dist(env).exists()


def test_stale_files_names_the_manifest_and_an_old_report_without_a_digest(verified_env):
    from bank.schema import Report

    env = verified_env
    report = Report.model_validate(read_json(env.dir / "report.json"))
    assert stale_files(env.dir, report) == []
    (env.dir / "tests" / "manifest.json").write_text("{}", encoding="utf-8")
    assert stale_files(env.dir, report) == ["tests/manifest.json"]
    old = report.model_copy(update={"tests_digest": None})  # báo cáo của bản verify cũ (chưa ghim manifest)
    assert stale_files(env.dir, old) == ["tests/manifest.json"]
    (env.dir / "tests" / "manifest.json").unlink()
    assert stale_files(env.dir, report) == ["tests/manifest.json"] and stale_files(env.dir, old) == []  # chưa kiểm định ra test nào: không có gì để lệch


# ---------------------------------------------------------------------------------------------------------------- M4: duyệt gắn với nội dung

def package_digest_of(env: ToyEnv) -> str:
    report = read_json(env.dir / "report.json")
    return pipeline.package_digest(report["package_files"], report["tests_digest"])


def test_approve_writes_a_digest_bound_approval_and_touches_nothing_else(verified_env):
    env = verified_env
    before = read_json(env.dir / "problem.json")
    text_before = (env.dir / "problem.json").read_text(encoding="utf-8")
    files_before = pipeline.package_files(env.dir)
    approved = approve_problem(env.dir, "Minh Lam")
    after = read_json(env.dir / "problem.json")
    assert set(approved) == {"by", "at", "package_digest"} and approved["by"] == "Minh Lam" and approved["package_digest"] == package_digest_of(env)
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", approved["at"]) and after["approved"] == approved
    assert {k: v for k, v in after.items() if k != "approved"} == {k: v for k, v in before.items() if k != "approved"}  # không đụng gì khác
    text_after = (env.dir / "problem.json").read_text(encoding="utf-8")
    assert text_after.replace(json.dumps(approved), "null", 1) == text_before  # `"approved": null` được thay tại chỗ, không định dạng lại phần còn lại
    assert pipeline.package_files(env.dir) == files_before and not list(env.dir.glob(".*.tmp*"))  # báo cáo không cũ đi, không sót file tạm
    again = approve_problem(env.dir, "Minh Lam", at="2026-12-01T00:00:00Z")  # duyệt lại: thay mục cũ
    assert read_json(env.dir / "problem.json")["approved"] == again and again["at"] == "2026-12-01T00:00:00Z" and again["package_digest"] == approved["package_digest"]
    assert (env.dir / "problem.json").read_text(encoding="utf-8").count('"approved"') == 1


def test_approve_keeps_the_formatting_of_problem_json(verified_env):
    """`"approved": null` được thay tại chỗ: diff của problem.json chỉ có mục `approved`."""
    env = verified_env
    path = env.dir / "problem.json"
    path.write_text(json.dumps(read_json(path), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    repin(env)
    before = path.read_text(encoding="utf-8")
    approved = approve_problem(env.dir, "x")
    after = path.read_text(encoding="utf-8")
    assert after.replace(json.dumps(approved), "null", 1) == before and after.endswith("\n")


@pytest.mark.parametrize("breakage", ["fail", "stale_package", "stale_manifest", "no_report", "no_digest"])
def test_approve_needs_a_passing_fresh_report(verified_env, breakage):
    env = verified_env
    if breakage == "fail":
        edit_json(env.dir / "report.json", status="fail", fail_reasons=["step5: x"])
    elif breakage == "stale_package":
        (env.dir / "gen" / "generator.py").write_text((env.dir / "gen" / "generator.py").read_text(encoding="utf-8") + "\n# edited\n", encoding="utf-8")
    elif breakage == "stale_manifest":
        (env.dir / "tests" / "manifest.json").write_text("{}", encoding="utf-8")
    elif breakage == "no_report":
        (env.dir / "report.json").unlink()
    else:
        report = read_json(env.dir / "report.json")
        report.pop("tests_digest")
        (env.dir / "report.json").write_text(json.dumps(report), encoding="utf-8")
    before = (env.dir / "problem.json").read_bytes()
    with pytest.raises(BuildError) as e:
        approve_problem(env.dir, "reviewer")
    assert TOY_ID in str(e.value) and "verify" in str(e.value) and (env.dir / "problem.json").read_bytes() == before


def test_approve_needs_a_name(verified_env):
    for by in ("", "  ", None):
        with pytest.raises(BuildError, match="--by"):
            approve_problem(verified_env.dir, by)
    assert read_json(verified_env.dir / "problem.json")["approved"] is None


def test_an_approval_is_void_once_the_content_changes_and_is_verified_again(verified_env):
    """M4: duyệt, rồi sửa bài và kiểm định lại → `approved` cũ không cho bài lọt vào gói; duyệt lại thì được."""
    env = verified_env
    approve(env)
    assert build(env)["draft"] is False
    edit_json(env.dir / "problem.json", statement={"vi": "đã sửa", "en": "edited"})
    with pytest.raises(BuildError, match="stale"):  # chưa kiểm định lại: báo cáo cũ
        build(env)
    repin(env, reapprove=False)  # kiểm định lại (giả lập): báo cáo mới, nội dung khác; `approved` còn là của nội dung cũ
    with pytest.raises(BuildError) as e:
        build(env)
    assert TOY_ID in str(e.value) and "out of date" in str(e.value) and "approve" in str(e.value) and "--allow-unreviewed" in str(e.value)
    draft = build(env, allow_unreviewed=True)
    assert draft["draft"] is True and [p["id"] for p in draft["problems"]] == [TOY_ID]  # xem như chưa duyệt
    approve(env)
    assert build(env)["draft"] is False


def test_a_report_that_is_not_pass_never_counts_as_approved(verified_env):
    # #43: `approved` còn khớp digest nhưng kiểm định lại cho `fail` thì không được hiện là "đã duyệt" (BAO-CAO đếm theo hàm này)
    env = verified_env
    approve(env)
    meta, report = load_problem(env.dir).meta, read_report(env.dir)
    assert approval_state(meta, report) == "approved"
    assert approval_state(meta, report.model_copy(update={"status": "fail", "fail_reasons": ["step5: x"]})) == "outdated"
    assert approval_state(meta.model_copy(update={"approved": None}), report.model_copy(update={"status": "fail"})) == "none"  # chưa duyệt vẫn là "none"


def test_an_approval_by_hand_without_the_digest_is_rejected(verified_env):
    edit_json(verified_env.dir / "problem.json", approved={"by": "reviewer", "at": "2026-11-17"})
    with pytest.raises(BuildError, match="package_digest"):
        build(verified_env, allow_unreviewed=True)
    edit_json(verified_env.dir / "problem.json", approved={"by": "reviewer", "at": "2026-11-17", "package_digest": "0" * 64})
    with pytest.raises(BuildError, match="out of date"):
        build(verified_env)


def test_package_digest_covers_files_and_tests():
    a = pipeline.package_digest({"x": "1" * 64, "y": "2" * 64}, "3" * 64)
    assert a == pipeline.package_digest({"y": "2" * 64, "x": "1" * 64}, "3" * 64) and re.fullmatch(r"[0-9a-f]{64}", a)
    assert a != pipeline.package_digest({"x": "1" * 64, "y": "4" * 64}, "3" * 64) and a != pipeline.package_digest({"x": "1" * 64, "y": "2" * 64}, "4" * 64)
    assert a != pipeline.package_digest({"x": "1" * 64}, "3" * 64) and pipeline.package_digest({"x": "1" * 64}, None) != pipeline.package_digest({"x": "1" * 64}, "3" * 64)


# ---------------------------------------------------------------------------------------------------------------- CLI

def run_cli_cmd(env, *argv, problems_root=None):
    return cli.main(["--problems-root", str(problems_root or env.problems_root), "--data-dir", str(env.data_dir), *argv])


def run_cli(env, *extra, problems_root=None):
    return run_cli_cmd(env, "build", *extra, problems_root=problems_root)


def test_cli_build_prints_counts_and_the_size(verified_env, capsys):
    env = verified_env
    approve(env)
    assert run_cli(env, "--version", "9.1", "--out", str(dist(env))) == 0
    out = capsys.readouterr()
    path = dist(env) / "bank-9.1.json"
    assert path.is_file() and str(path) in out.out and out.err == ""
    assert "1 problems" in out.out and "30 tests" in out.out and "MB" in out.out and "draft" not in out.out
    assert "def solution" not in out.out and "[[" not in out.out  # không có code / input


def test_cli_build_unapproved_is_exit_1_unless_allowed(verified_env, capsys):
    env = verified_env
    assert run_cli(env, "--version", "1", "--out", str(dist(env))) == 1
    err = capsys.readouterr().err
    assert err.startswith("error: ") and TOY_ID in err and "approved" in err and not dist(env).exists()
    assert run_cli(env, "--version", "1", "--allow-unreviewed", "--out", str(dist(env))) == 0
    assert "draft" in capsys.readouterr().out and read_json(dist(env) / "bank-1.json")["draft"] is True


def test_cli_build_requires_a_version_and_defaults_to_bank_dist(verified_env, monkeypatch, tmp_path):
    from bank import paths

    approve(verified_env)
    with pytest.raises(SystemExit):
        run_cli(verified_env)
    monkeypatch.setattr(paths, "dist_dir", lambda: tmp_path / "default-dist")
    assert run_cli(verified_env, "--version", "2") == 0
    assert (tmp_path / "default-dist" / "bank-2.json").is_file()


def test_bank_dist_is_git_ignored():
    import subprocess

    from bank import paths

    if shutil.which("git") is None:
        pytest.skip("git is not installed")
    probe = paths.AI_SERVICES / "bank" / "dist" / "bank-x.json"
    done = subprocess.run(["git", "check-ignore", "-q", str(probe)], cwd=paths.AI_SERVICES, capture_output=True)
    if done.returncode == 128:
        pytest.skip("not a git checkout")
    assert done.returncode == 0  # 0 = bị bỏ qua


def test_cli_approve_binds_the_approval_and_build_accepts_it(verified_env, capsys):
    env = verified_env
    assert run_cli_cmd(env, "approve", TOY_ID, "--by", "Minh Lam") == 0
    out = capsys.readouterr()
    assert f"{TOY_ID} approved by Minh Lam" in out.out and out.err == ""
    assert read_json(env.dir / "problem.json")["approved"]["package_digest"] == package_digest_of(env)
    assert run_cli(env, "--version", "1", "--out", str(dist(env))) == 0 and read_json(dist(env) / "bank-1.json")["draft"] is False
    assert run_cli_cmd(env, "approve", "toy", "--by", "Minh Lam") == 0  # tên thư mục cũng được


def test_cli_approve_refuses_a_stale_failed_or_unknown_problem_and_needs_by(verified_env, capsys):
    env = verified_env
    (env.dir / "gen" / "generator.py").write_text((env.dir / "gen" / "generator.py").read_text(encoding="utf-8") + "\n# edited\n", encoding="utf-8")
    assert run_cli_cmd(env, "approve", TOY_ID, "--by", "x") == 1
    err = capsys.readouterr().err
    assert err.startswith("error: ") and TOY_ID in err and "stale" in err and read_json(env.dir / "problem.json")["approved"] is None
    assert run_cli_cmd(env, "approve", "p-0042", "--by", "x") == 1 and capsys.readouterr().err.startswith("error: no problem 'p-0042'")
    with pytest.raises(SystemExit):  # --by bắt buộc
        run_cli_cmd(env, "approve", TOY_ID)
    with pytest.raises(SystemExit):
        run_cli_cmd(env, "approve", TOY_ID, "--by")
