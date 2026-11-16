"""Nguồn CodeContests: tải / liệt kê / trích. Không mạng (httpx.MockTransport), dữ liệu là parquet giả dựng bằng pyarrow."""
import csv
import hashlib
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import httpx
import pytest

from bank import cli
from bank.sources import codecontests as cc

from .fixtures import NAME_A, NAME_B, PY2_SENTINEL, install_fixture, problem_a

AI_SERVICES = Path(__file__).resolve().parents[2]

EXPECTED_COLUMNS = [
    "name", "cf_rating", "cf_tags", "topics_goi_y",
    "n_correct_py3", "n_correct_cpp", "n_correct_java",
    "n_incorrect_py3", "n_incorrect_cpp", "n_incorrect_java",
    "n_tests_pub", "n_tests_priv", "n_tests_gen",
    "time_limit_ms", "memory_mb", "multi_answer_hint", "has_file_io",
]  # fmt: skip


@pytest.fixture
def env(tmp_path):
    data_dir = tmp_path / "data"
    files = install_fixture(data_dir)
    problems_root = tmp_path / "problems"
    return data_dir, problems_root, files, data_dir / "raw" / files["valid"][0]


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _lock(problems_root: Path, pid: str) -> dict:
    return json.loads((problems_root / pid / "source.lock.json").read_text(encoding="utf-8"))


# ---------------------------------------------------------------- hằng số ghim

def test_pinned_revision_and_hashes():
    assert cc.REVISION == "802411c3010cb00d1b05bad57ca77365a3c699d6"
    assert set(cc.FILES) == {"valid", "test"}
    for name, sha in cc.FILES.values():
        assert re.fullmatch(r"[0-9a-f]{64}", sha) and name.endswith(".parquet") and "/" not in name
    assert cc.FILES["test"][1].startswith("aa426cbdb202")
    assert cc.FILES["valid"][1].startswith("02e8c1ccedae")


# ---------------------------------------------------------------- fetch

def _client(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True)


def test_fetch_rejects_bad_sha256(tmp_path):
    calls = []

    def handler(request):
        calls.append(str(request.url))
        return httpx.Response(200, content=b"definitely not the pinned parquet")

    files = {"valid": ("fake.parquet", "0" * 64)}
    with pytest.raises(cc.ChecksumError):
        cc.fetch("valid", tmp_path, files=files, client=_client(handler))
    assert not (tmp_path / "raw" / "fake.parquet").exists()
    assert not (tmp_path / "raw" / "fake.parquet.part").exists()
    assert calls == [f"https://huggingface.co/datasets/deepmind/code_contests/resolve/{cc.REVISION}/data/fake.parquet"]


def test_fetch_renames_after_verify_and_skips_when_present(tmp_path):
    body = b"pretend parquet bytes" * 1000
    files = {"valid": ("ok.parquet", hashlib.sha256(body).hexdigest())}
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(200, content=body)

    path = cc.fetch("valid", tmp_path, files=files, client=_client(handler))
    assert path == tmp_path / "raw" / "ok.parquet" and path.read_bytes() == body
    assert not (tmp_path / "raw" / "ok.parquet.part").exists()
    assert cc.fetch("valid", tmp_path, files=files, client=_client(handler)) == path
    assert len(calls) == 1  # lần hai: file đã có và đúng hash → không tải lại


def test_fetch_replaces_corrupt_existing_file_and_reports_http_errors(tmp_path):
    body = b"good"
    files = {"valid": ("ok.parquet", hashlib.sha256(body).hexdigest())}
    raw = tmp_path / "raw"
    raw.mkdir()
    (raw / "ok.parquet").write_bytes(b"corrupt")
    assert cc.fetch("valid", tmp_path, files=files, client=_client(lambda r: httpx.Response(200, content=body))).read_bytes() == body
    (raw / "ok.parquet").unlink()
    with pytest.raises(cc.FetchError, match="404"):
        cc.fetch("valid", tmp_path, files=files, client=_client(lambda r: httpx.Response(404)))
    assert not (raw / "ok.parquet.part").exists()


def test_fetch_unknown_split(tmp_path):
    with pytest.raises(ValueError, match="split"):
        cc.fetch("train", tmp_path)


# ---------------------------------------------------------------- đọc parquet

def test_iter_problems_reads_selected_columns_only(env):
    _, _, _, path = env
    rows = list(cc.iter_problems(path, columns=["name", "cf_rating"]))
    assert [r["name"] for r in rows] == [NAME_A, NAME_B] and [r["cf_rating"] for r in rows] == [800, 1500]
    assert set(rows[0]) == {"name", "cf_rating"}
    # cột lồng: chỉ lấy `solutions.language`, không có mã
    r = next(cc.iter_problems(path, columns=["solutions.language"]))
    assert r["solutions"] == {"language": problem_a()["solutions"]["language"]}
    assert len(list(cc.iter_problems(path))) == 2


# ---------------------------------------------------------------- candidates

def test_candidates_csv_columns(env, tmp_path):
    _, _, _, path = env
    out = tmp_path / "out" / "candidates.csv"
    assert cc.candidates([path], out) == 2
    with out.open(newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        rows = list(reader)
    assert reader.fieldnames == EXPECTED_COLUMNS == cc.CANDIDATE_COLUMNS
    a, b = rows
    assert a["name"] == NAME_A and a["cf_rating"] == "800" and a["cf_tags"] == "implementation;math"
    assert a["topics_goi_y"] == "array-string"
    # Python 2 (ngôn ngữ 1) không tính: đúng = [py2, cpp, py3, java, cpp]; sai = [py3, py2, cpp, java, py3, py3]
    assert (a["n_correct_py3"], a["n_correct_cpp"], a["n_correct_java"]) == ("1", "2", "1")
    assert (a["n_incorrect_py3"], a["n_incorrect_cpp"], a["n_incorrect_java"]) == ("3", "1", "1")
    assert (a["n_tests_pub"], a["n_tests_priv"], a["n_tests_gen"]) == ("1", "2", "3")
    assert (a["time_limit_ms"], a["memory_mb"], a["multi_answer_hint"], a["has_file_io"]) == ("2500", "256", "0", "0")
    assert b["topics_goi_y"] == "dynamic-programming;greedy;graph-bfs-dfs"
    assert (b["n_correct_py3"], b["n_correct_cpp"], b["n_correct_java"]) == ("20", "20", "20")
    assert (b["memory_mb"], b["multi_answer_hint"], b["has_file_io"]) == ("256", "1", "1")


def test_topic_suggestions_follow_tag_table():
    f = cc.suggest_topics
    assert f(["two pointers"]) == ["two-pointers-sliding-window"]
    assert f(["dp", "greedy"]) == ["dynamic-programming", "greedy"]
    assert f(["dfs and similar", "graphs", "trees", "shortest paths"]) == ["graph-bfs-dfs"]
    assert f(["sortings", "binary search"]) == ["sorting-binary-search"]
    assert f(["hashing"]) == ["hash-table"]
    assert f(["strings", "implementation"]) == ["array-string"]
    assert f(["data structures"]) == ["stack-queue"]
    assert f(["math", "number theory"]) == []


def test_summarize_candidates_counts_bands_and_enough(env, tmp_path):
    _, _, _, path = env
    out = tmp_path / "c.csv"
    cc.candidates([path], out)
    s = cc.summarize_candidates(out)
    assert s["total"] == 2
    assert s["bands"] == {"<=1200": 1, "1300-1600": 1, "1700-2100": 0, "other": 0}
    # A chỉ có 4 lời giải đúng chạy được (< 5); B có 60 đúng / 50 sai
    assert s["enough"] == 1 and s["enough_by_band"] == {"<=1200": 0, "1300-1600": 1, "1700-2100": 0, "other": 0}


def test_rating_band_edges():
    assert [cc.rating_band(r) for r in (800, 1200, 1300, 1600, 1700, 2100, 2200, 0, 1250)] == [
        "<=1200", "<=1200", "1300-1600", "1300-1600", "1700-2100", "1700-2100", "other", "other", "other",
    ]  # fmt: skip


# ---------------------------------------------------------------- extract

def test_extract_skips_python2(env):
    data_dir, problems_root, files, _ = env
    work = cc.extract(NAME_A, "p-0001", data_dir, problems_root=problems_root, files=files)
    assert work == data_dir / "work" / "p-0001"
    lock = _lock(problems_root, "p-0001")
    assert {s["language"] for s in lock["correct"] + lock["incorrect"]} <= {"python3", "cpp17", "java17"}
    assert [s["index"] for s in lock["correct"]] == [1, 2, 3, 4]  # chỉ số trong danh sách nguồn; 0 = Python 2
    assert [s["index"] for s in lock["incorrect"]] == [0, 2, 3, 4, 5]  # 1 = Python 2
    for f in work.rglob("*"):
        if f.is_file():
            assert PY2_SENTINEL not in f.read_text(encoding="utf-8")
    assert {p.suffix for p in (work / "solutions").rglob("*") if p.is_file()} <= {".py", ".cpp", ".java"}
    assert len(list((work / "solutions" / "correct").iterdir())) == 4
    assert len(list((work / "solutions" / "incorrect").iterdir())) == 5


def test_extract_layout_meta_and_lock_contents(env):
    data_dir, problems_root, files, path = env
    work = cc.extract(NAME_A, "p-0001", data_dir, problems_root=problems_root, files=files)
    assert (work / "statement.md").read_text(encoding="utf-8") == problem_a()["description"]
    for grp, n in (("public", 1), ("private", 2), ("generated", 3)):
        assert sorted(p.name for p in (work / "tests" / grp).iterdir()) == sorted(f"{i:03d}.{e}" for i in range(n) for e in ("in", "out"))
    assert (work / "tests" / "private" / "001.in").read_bytes() == b"0 0\n"
    assert (work / "tests" / "private" / "001.out").read_bytes() == b"0\n"
    meta = json.loads((work / "meta.json").read_text(encoding="utf-8"))
    assert meta["name"] == NAME_A and meta["cf_contest_id"] == 1000 and meta["cf_index"] == "A" and meta["cf_rating"] == 800
    assert meta["cf_tags"] == ["implementation", "math"] and meta["time_limit_ms"] == 2500 and meta["memory_mb"] == 256
    assert meta["source_url"] == "https://codeforces.com/contest/1000/problem/A"
    assert meta["tests"] == {"public": 1, "private": 2, "generated": 3}
    assert meta["solutions"]["correct"] == {"source": 5, "usable": 4, "selected": 4}
    assert meta["solutions"]["incorrect"] == {"source": 6, "usable": 5, "selected": 5}

    lock = _lock(problems_root, "p-0001")
    assert lock["dataset"] == "deepmind/code_contests" and lock["revision"] == cc.REVISION and lock["license"] == "cc-by-4.0"
    assert lock["split"] == "valid" and lock["file"] == path.name and lock["file_sha256"] == _sha(path)
    assert lock["name"] == NAME_A and lock["problem_id"] == "p-0001"
    assert lock["selection"] == {"seed": "p-0001", "max_correct": 40, "max_incorrect": 30}
    assert lock["meta_sha256"] == _sha(work / "meta.json")  # #29: meta.json cũng được khoá, như mọi file nguồn khác
    first = lock["correct"][0]
    assert first == {
        "file": "solutions/correct/000.cpp", "index": 1, "language": "cpp17",
        "sha256": hashlib.sha256(b"ok1 lang2").hexdigest(),
    }  # fmt: skip
    for s in lock["correct"] + lock["incorrect"]:
        assert _sha(work / s["file"]) == s["sha256"]
    assert set(lock["tests"]) == {f"tests/{g}/{i:03d}.{e}" for g, n in (("public", 1), ("private", 2), ("generated", 3)) for i in range(n) for e in ("in", "out")}
    for rel, sha in lock["tests"].items():
        assert _sha(work / rel) == sha


def test_extract_ref_b_is_first_cpp_correct_or_null(env, tmp_path):
    data_dir, problems_root, files, _ = env
    cc.extract(NAME_A, "p-0001", data_dir, problems_root=problems_root, files=files)
    assert _lock(problems_root, "p-0001")["ref_b"] == "solutions/correct/000.cpp"
    # không có C++ đúng → null
    row = problem_a()
    row["solutions"] = {"language": [3, 4], "solution": ["p3", "j4"]}
    d2 = tmp_path / "d2"
    files2 = install_fixture(d2, rows=[row])
    cc.extract(NAME_A, "p-0002", d2, problems_root=problems_root, files=files2)
    assert _lock(problems_root, "p-0002")["ref_b"] is None


def test_extract_caps_and_language_balance(env):
    data_dir, problems_root, files, _ = env
    cc.extract(NAME_B, "p-0002", data_dir, problems_root=problems_root, files=files)
    lock = _lock(problems_root, "p-0002")
    assert len(lock["correct"]) == 40 and len(lock["incorrect"]) == 30
    by_lang = lambda items: sorted(sum(1 for s in items if s["language"] == l) for l in ("python3", "cpp17", "java17"))  # noqa: E731
    assert by_lang(lock["correct"]) == [13, 13, 14]
    assert by_lang(lock["incorrect"]) == [10, 10, 10]
    assert [s["index"] for s in lock["correct"]] == sorted(s["index"] for s in lock["correct"])  # thứ tự theo nguồn
    first_cpp = next(s for s in lock["correct"] if s["language"] == "cpp17")
    assert lock["ref_b"] == first_cpp["file"]


def test_extract_lock_is_deterministic(env, tmp_path):
    data_dir, problems_root, files, path = env
    cc.extract(NAME_B, "p-0002", data_dir, problems_root=problems_root, files=files)
    first = (problems_root / "p-0002" / "source.lock.json").read_bytes()
    cc.extract(NAME_B, "p-0002", data_dir, problems_root=problems_root, files=files)  # cùng thư mục, chạy lại
    assert (problems_root / "p-0002" / "source.lock.json").read_bytes() == first
    d2, pr2 = tmp_path / "other-data", tmp_path / "other-problems"  # thư mục khác, cùng nội dung nguồn
    (d2 / "raw").mkdir(parents=True)
    shutil.copy(path, d2 / "raw" / path.name)
    cc.extract(NAME_B, "p-0002", d2, problems_root=pr2, files=files)
    assert (pr2 / "p-0002" / "source.lock.json").read_bytes() == first
    # seed = id: id khác → chọn khác (cùng bài)
    cc.extract(NAME_B, "p-0003", data_dir, problems_root=problems_root, files=files)
    assert [s["index"] for s in _lock(problems_root, "p-0003")["correct"]] != [s["index"] for s in json.loads(first)["correct"]]


def test_extract_re_run_clears_stale_files(env):
    data_dir, problems_root, files, _ = env
    work = cc.extract(NAME_A, "p-0001", data_dir, problems_root=problems_root, files=files)
    stale = work / "solutions" / "correct" / "099.cpp"
    stale.write_text("stale")
    cc.extract(NAME_A, "p-0001", data_dir, problems_root=problems_root, files=files)
    assert not stale.exists()


def test_extract_validates_inputs_and_source_hash(env):
    data_dir, problems_root, files, _ = env
    with pytest.raises(ValueError, match="problem id"):
        cc.extract(NAME_A, "../evil", data_dir, problems_root=problems_root, files=files)
    with pytest.raises(cc.ExtractError, match="not found"):
        cc.extract("9999_Z. Nope", "p-0009", data_dir, problems_root=problems_root, files=files)
    with pytest.raises(cc.ChecksumError):  # parquet không khớp hash ghim → không đọc
        cc.extract(NAME_A, "p-0001", data_dir, problems_root=problems_root, files={"valid": (files["valid"][0], "0" * 64)})
    assert not (data_dir / "work" / "p-0009").exists() and not (problems_root / "p-0009").exists()


# ---------------------------------------------------------------- CLI

def test_cli_help_runs_under_isolated_interpreter():
    r = subprocess.run([sys.executable, "-I", "bank/cli.py", "--help"], cwd=AI_SERVICES, capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    for word in ("fetch", "candidates", "extract", "--problems-root", "--data-dir", "--judge-url", "--judge-key-file"):
        assert word in r.stdout


def test_cli_candidates_and_extract(env, monkeypatch, capsys, tmp_path):
    data_dir, problems_root, files, _ = env
    monkeypatch.setattr(cc, "FILES", files)
    out = tmp_path / "cands.csv"
    # tuỳ chọn chung đứng trước hoặc sau tên lệnh đều được
    assert cli.main(["--data-dir", str(data_dir), "candidates", "--out", str(out)]) == 0
    printed = capsys.readouterr().out
    assert "<=1200" in printed and "1300-1600" in printed and "1700-2100" in printed and "other" in printed
    assert out.exists()
    assert cli.main(["extract", NAME_A, "p-0001", "--problems-root", str(problems_root), "--data-dir", str(data_dir)]) == 0
    assert (problems_root / "p-0001" / "source.lock.json").exists() and (data_dir / "work" / "p-0001" / "meta.json").exists()
    assert "p-0001" in capsys.readouterr().out
    assert cli.main(["extract", "no such", "p-0005", "--problems-root", str(problems_root), "--data-dir", str(data_dir)]) == 1
    assert "not found" in capsys.readouterr().err


def test_cli_fetch_passes_each_split(monkeypatch, tmp_path, capsys):
    seen = []
    monkeypatch.setattr(cc, "fetch", lambda split, data_dir, **kw: seen.append((split, Path(data_dir))) or Path(data_dir) / f"{split}.parquet")
    assert cli.main(["fetch", "--split", "valid", "--split", "test", "--data-dir", str(tmp_path)]) == 0
    assert seen == [("valid", tmp_path), ("test", tmp_path)]
    seen.clear()
    assert cli.main(["--data-dir", str(tmp_path), "fetch"]) == 0  # mặc định: mọi split
    assert [s for s, _ in seen] == ["valid", "test"]


def test_cli_defaults(monkeypatch, tmp_path):
    from bank import paths

    monkeypatch.setenv("BANK_DATA_DIR", str(tmp_path / "x"))
    args = cli.parse_args(["fetch"])
    assert args.data_dir == tmp_path / "x" == paths.data_dir()
    assert args.problems_root == paths.problems_root() == AI_SERVICES / "bank" / "problems"
    assert args.judge_url == "http://127.0.0.1:8765"
    assert args.judge_key_file == AI_SERVICES / "judge" / ".env.judge"
    monkeypatch.delenv("BANK_DATA_DIR")
    assert paths.data_dir() == Path.home() / "datasets" / "voxhire-kho-de"
