"""CodeContests (DeepMind, CC BY 4.0) — tải, liệt kê ứng viên, trích một bài.

Dữ liệu là KHÔNG TIN CẬY: chỉ đọc parquet bằng pyarrow, không import / chạy bất cứ thứ gì trong dữ liệu, không đặt cwd vào thư mục dữ liệu,
tên bài không bao giờ thành đường dẫn. RAM hẹp: đọc theo lô nhỏ (`iter_batches`), mỗi lệnh chỉ chọn các cột nó cần (cột lồng chọn bằng đường
dẫn chấm, ví dụ `solutions.language` để đếm mà không đọc mã).

Ngôn ngữ trong dữ liệu: 0 chưa rõ, 1 Python 2 (bỏ qua), 2 C++, 3 Python 3, 4 Java. Ngôn ngữ của judge: cpp17, python3, java17.
"""
import csv
import hashlib
import itertools
import json
import os
import random
import re
import shutil
from collections import Counter
from collections.abc import Iterator, Sequence
from pathlib import Path

import httpx

# Host hẹp RAM và tests chạy dưới `ulimit -v`: pyarrow mặc định mở 1 luồng mỗi lõi (20 lõi ≈ 1 GB bộ nhớ ảo) và dùng mimalloc (≈ +1 GB sau lần
# đọc đầu), đủ làm sập uvicorn trong cùng tiến trình pytest. Đọc theo lô nhỏ chỉ cần ít luồng → đặt TRƯỚC khi import pyarrow (không ghi đè nếu
# người dùng đã đặt).
for _k, _v in {"OMP_NUM_THREADS": "2", "ARROW_IO_THREADS": "2", "ARROW_DEFAULT_MEMORY_POOL": "system"}.items():
    os.environ.setdefault(_k, _v)
import pyarrow.parquet as pq  # noqa: E402

from bank import paths  # noqa: E402
from bank.schema import LockSolution, Selection, SourceLock  # noqa: E402

DATASET = "deepmind/code_contests"
REVISION = "802411c3010cb00d1b05bad57ca77365a3c699d6"
LICENSE = "cc-by-4.0"
BASE_URL = f"https://huggingface.co/datasets/{DATASET}/resolve/{REVISION}/data"
# split → (tên file, sha256 = LFS oid lấy từ API cây dataset tại revision ghim)
FILES: dict[str, tuple[str, str]] = {
    "valid": ("valid-00000-of-00001-5e672c5751f060d3.parquet", "02e8c1ccedae716f1e43cc813fcb7823c3db666ea92638820aba80e8cef451ab"),
    "test": ("test-00000-of-00001-9c49eeff30aacaa8.parquet", "aa426cbdb202bf8703b658bcb31fd1878ca7cfd33ca07d3b703dc94ca6a2b651"),
}
MAX_DOWNLOAD_BYTES = 512 * 1024 * 1024  # file thật ≤ 64 MB; trần này chỉ để một máy chủ sai không làm đầy đĩa
MAX_CORRECT = 40
MAX_INCORRECT = 30
MIN_CORRECT_RUNNABLE = 5
MIN_INCORRECT_RUNNABLE = 10

LANG_PY2 = 1
# mã ngôn ngữ nguồn → (tên judge, đuôi file, nhãn cột CSV)
USABLE_LANGS: dict[int, tuple[str, str, str]] = {2: ("cpp17", "cpp", "cpp"), 3: ("python3", "py", "py3"), 4: ("java17", "java", "java")}

_PROBLEM_ID = re.compile(r"p-[0-9]{4}")
_NO_FILE_IO = {"", "stdin", "stdout", "standard input", "standard output"}
_MULTI_ANSWER_PHRASES = (
    "print any", "output any", "any of them", "any valid", "any correct", "any possible", "any such", "any suitable", "any one of",
    "if there are multiple", "if there are several", "if there are many", "multiple answers", "multiple solutions", "several answers",
    "several solutions", "in any order", "any of the answers", "any answer", "any solution",
)  # fmt: skip
_TAG_TOPICS: dict[str, str] = {
    "two pointers": "two-pointers-sliding-window",
    "dp": "dynamic-programming",
    "greedy": "greedy",
    "graphs": "graph-bfs-dfs", "dfs and similar": "graph-bfs-dfs", "shortest paths": "graph-bfs-dfs", "trees": "graph-bfs-dfs",
    "sortings": "sorting-binary-search", "binary search": "sorting-binary-search",
    "hashing": "hash-table",
    "strings": "array-string", "implementation": "array-string",
    "data structures": "stack-queue",
}  # fmt: skip
CANDIDATE_COLUMNS = [
    "name", "cf_rating", "cf_tags", "topics_goi_y",
    "n_correct_py3", "n_correct_cpp", "n_correct_java",
    "n_incorrect_py3", "n_incorrect_cpp", "n_incorrect_java",
    "n_tests_pub", "n_tests_priv", "n_tests_gen",
    "time_limit_ms", "memory_mb", "multi_answer_hint", "has_file_io",
]  # fmt: skip
_CANDIDATE_READ = [
    "name", "description", "cf_rating", "cf_tags", "time_limit", "memory_limit_bytes", "input_file", "output_file",
    "solutions.language", "incorrect_solutions.language",
    "public_tests.input", "private_tests.input", "generated_tests.input",
]  # fmt: skip
_EXTRACT_READ = [
    "name", "description", "public_tests", "private_tests", "generated_tests", "solutions", "incorrect_solutions",
    "cf_contest_id", "cf_index", "cf_rating", "cf_tags", "time_limit", "memory_limit_bytes", "input_file", "output_file",
]  # fmt: skip
BANDS = ("<=1200", "1300-1600", "1700-2100", "other")


class SourceError(RuntimeError):
    pass


class FetchError(SourceError):
    pass


class ChecksumError(FetchError):
    pass


class ExtractError(SourceError):
    pass


# ---------------------------------------------------------------- fetch

def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


def _file_spec(split: str, files: "dict[str, tuple[str, str]] | None") -> tuple[str, str]:
    table = FILES if files is None else files
    if split not in table:
        raise ValueError(f"unknown split {split!r} (known: {', '.join(table)})")
    name, sha = table[split]
    if Path(name).name != name:
        raise ValueError(f"bad file name for split {split!r}")
    return name, sha


def fetch(split: str, data_dir: Path, *, files: "dict[str, tuple[str, str]] | None" = None, client: "httpx.Client | None" = None) -> Path:
    """Tải parquet của `split` vào <data_dir>/raw/: ghi .part, kiểm sha256, rồi đổi tên. Sai hash → xoá .part và báo lỗi.
    File đã có đúng hash thì không tải lại."""
    name, sha = _file_spec(split, files)
    raw = paths.raw_dir(data_dir)
    raw.mkdir(parents=True, exist_ok=True)
    final, part = raw / name, raw / f"{name}.part"
    if final.is_file() and sha256_file(final) == sha:
        return final
    own = client is None
    http = httpx.Client(timeout=httpx.Timeout(60.0, connect=15.0), follow_redirects=True) if own else client
    try:
        h, total = hashlib.sha256(), 0
        try:
            with http.stream("GET", f"{BASE_URL}/{name}") as r:
                if r.status_code != 200:
                    raise FetchError(f"download of {name} failed: HTTP {r.status_code}")
                with part.open("wb") as f:
                    for chunk in r.iter_bytes(1 << 20):
                        total += len(chunk)
                        if total > MAX_DOWNLOAD_BYTES:
                            raise FetchError(f"download of {name} exceeds {MAX_DOWNLOAD_BYTES} bytes")
                        h.update(chunk)
                        f.write(chunk)
        except httpx.HTTPError as e:
            raise FetchError(f"download of {name} failed: {type(e).__name__}") from e
        if h.hexdigest() != sha:
            raise ChecksumError(f"sha256 mismatch for {name}: expected {sha[:12]}..., got {h.hexdigest()[:12]}...")
        os.replace(part, final)
        return final
    except BaseException:
        part.unlink(missing_ok=True)
        raise
    finally:
        if own:
            http.close()


def verified_path(split: str, data_dir: Path, files: "dict[str, tuple[str, str]] | None" = None) -> "Path | None":
    """Đường dẫn parquet của split trong <data_dir>/raw/ nếu có (đã kiểm sha256, sai → ChecksumError); chưa tải → None."""
    name, sha = _file_spec(split, files)
    path = paths.raw_dir(data_dir) / name
    if not path.is_file():
        return None
    if sha256_file(path) != sha:
        raise ChecksumError(f"{path.name} does not match its pinned sha256 (re-run fetch)")
    return path


# ---------------------------------------------------------------- đọc parquet

def iter_problems(path: Path, columns: "Sequence[str] | None" = None, batch_size: int = 1) -> Iterator[dict]:
    """Từng bài một (dict) theo lô nhỏ. `columns`: chỉ đọc các cột này (cột lồng: 'solutions.language'); None = mọi cột."""
    with pq.ParquetFile(str(path)) as pf:
        for batch in pf.iter_batches(batch_size=batch_size, columns=list(columns) if columns is not None else None):
            yield from batch.to_pylist()


# ---------------------------------------------------------------- candidates

def suggest_topics(cf_tags: Sequence[str]) -> list[str]:
    out: list[str] = []
    for tag in cf_tags:
        topic = _TAG_TOPICS.get(tag)
        if topic and topic not in out:
            out.append(topic)
    return out


def rating_band(rating: "int | None") -> str:
    if not rating:
        return "other"
    if rating <= 1200:
        return "<=1200"
    if 1300 <= rating <= 1600:
        return "1300-1600"
    if 1700 <= rating <= 2100:
        return "1700-2100"
    return "other"


def _time_limit_ms(tl: "dict | None") -> int:
    return int((tl or {}).get("seconds") or 0) * 1000 + int((tl or {}).get("nanos") or 0) // 1_000_000


def _memory_mb(b: "int | None") -> int:
    if not b:
        return 0
    return b >> 20 if b % (1 << 20) == 0 else round(b / 1_000_000)  # CF ghi 256 MB là 256000000 hoặc 268435456


def _has_file_io(r: dict) -> int:
    return int(any((r.get(k) or "").strip().lower() not in _NO_FILE_IO for k in ("input_file", "output_file")))


def _multi_answer_hint(description: "str | None") -> int:
    text = " ".join((description or "").lower().split())
    return int(any(p in text for p in _MULTI_ANSWER_PHRASES))


def _lang_counts(sols: "dict | None") -> Counter:
    return Counter((sols or {}).get("language") or [])


def _n(tests: "dict | None") -> int:
    return len((tests or {}).get("input") or [])


def _candidate_row(r: dict) -> list:
    tags = list(r.get("cf_tags") or [])
    ok, bad = _lang_counts(r.get("solutions")), _lang_counts(r.get("incorrect_solutions"))
    return [
        r["name"], r.get("cf_rating") or 0, ";".join(tags), ";".join(suggest_topics(tags)),
        *(ok[code] for code in (3, 2, 4)), *(bad[code] for code in (3, 2, 4)),  # py3, cpp, java
        _n(r.get("public_tests")), _n(r.get("private_tests")), _n(r.get("generated_tests")),
        _time_limit_ms(r.get("time_limit")), _memory_mb(r.get("memory_limit_bytes")),
        _multi_answer_hint(r.get("description")), _has_file_io(r),
    ]  # fmt: skip


def candidates(paths_: Sequence[Path], out_csv: Path) -> int:
    """Ghi CSV ứng viên (mỗi bài một dòng, chỉ số đếm) cho mọi parquet trong `paths_`; trả số dòng."""
    out = Path(out_csv)
    out.parent.mkdir(parents=True, exist_ok=True)
    n = 0
    with out.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(CANDIDATE_COLUMNS)
        for path in paths_:
            for r in iter_problems(path, _CANDIDATE_READ, batch_size=64):
                w.writerow(_candidate_row(r))
                n += 1
    return n


def summarize_candidates(csv_path: Path) -> dict:
    """Số bài mỗi khoảng rating, và số bài có ≥ 5 lời giải đúng chạy được (py3/cpp/java) và ≥ 10 lời giải sai chạy được."""
    bands = dict.fromkeys(BANDS, 0)
    enough_by_band = dict.fromkeys(BANDS, 0)
    total = enough = 0
    with Path(csv_path).open(newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            band = rating_band(int(row["cf_rating"] or 0))
            ok = sum(int(row[f"n_correct_{k}"]) for k in ("py3", "cpp", "java"))
            bad = sum(int(row[f"n_incorrect_{k}"]) for k in ("py3", "cpp", "java"))
            total += 1
            bands[band] += 1
            if ok >= MIN_CORRECT_RUNNABLE and bad >= MIN_INCORRECT_RUNNABLE:
                enough += 1
                enough_by_band[band] += 1
    return {"total": total, "bands": bands, "enough": enough, "enough_by_band": enough_by_band}


# ---------------------------------------------------------------- extract

def _sha_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _select(usable: list[tuple[int, int, str]], limit: int, rng: random.Random) -> list[int]:
    """Chọn tất định tối đa `limit` chỉ số nguồn, cân theo ngôn ngữ (vòng tròn theo mã ngôn ngữ), trả về theo thứ tự nguồn."""
    by_lang: dict[int, list[int]] = {}
    for index, lang, _ in usable:
        by_lang.setdefault(lang, []).append(index)
    queues = [by_lang[lang] for lang in sorted(by_lang)]
    for q in queues:
        rng.shuffle(q)
    chosen: list[int] = []
    depth = 0
    while len(chosen) < limit and any(depth < len(q) for q in queues):
        for q in queues:
            if depth < len(q) and len(chosen) < limit:
                chosen.append(q[depth])
        depth += 1
    return sorted(chosen)


def _usable_solutions(sols: "dict | None") -> list[tuple[int, int, str]]:
    """(chỉ số nguồn, mã ngôn ngữ, mã) của lời giải chạy được: bỏ Python 2, ngôn ngữ lạ và mã rỗng."""
    langs, codes = (sols or {}).get("language") or [], (sols or {}).get("solution") or []
    return [(i, lang, code) for i, (lang, code) in enumerate(zip(langs, codes, strict=False)) if lang in USABLE_LANGS and (code or "").strip()]


def _locate(name: str, data_dir: Path, files: "dict[str, tuple[str, str]] | None") -> tuple[str, Path, int, str]:
    """(split, đường dẫn parquet, vị trí hàng, sha256) của bài tên `name` ở split nào đã tải."""
    table = FILES if files is None else files
    seen = False
    for split in table:
        path = verified_path(split, data_dir, table)
        if path is None:
            continue
        seen = True
        for i, r in enumerate(itertools.chain.from_iterable(iter_problems(path, ["name"], batch_size=256) for _ in (0,))):
            if r["name"] == name:
                return split, path, i, table[split][1]
    if not seen:
        raise ExtractError(f"no CodeContests files in {paths.raw_dir(data_dir)} (run fetch first)")
    raise ExtractError(f"problem not found: {name!r}")


def _write_tests(work: Path, group: str, tests: "dict | None") -> dict[str, str]:
    ins, outs = (tests or {}).get("input") or [], (tests or {}).get("output") or []
    if len(ins) != len(outs):
        raise ExtractError(f"{group} tests: {len(ins)} inputs but {len(outs)} outputs")
    folder = work / "tests" / group
    folder.mkdir(parents=True)
    width = max(3, len(str(max(len(ins) - 1, 0))))
    shas: dict[str, str] = {}
    for i, (a, b) in enumerate(zip(ins, outs, strict=True)):
        for ext, text in (("in", a), ("out", b)):
            data = (text or "").encode("utf-8")
            rel = f"tests/{group}/{i:0{width}d}.{ext}"
            (work / rel).write_bytes(data)
            shas[rel] = hashlib.sha256(data).hexdigest()
    return shas


def _write_solutions(work: Path, kind: str, rows: list[tuple[int, int, str]], chosen: list[int]) -> list[LockSolution]:
    by_index = {i: (lang, code) for i, lang, code in rows}
    folder = work / "solutions" / kind
    folder.mkdir(parents=True)
    out: list[LockSolution] = []
    for n, index in enumerate(chosen):
        lang, code = by_index[index]
        judge_lang, ext, _ = USABLE_LANGS[lang]
        rel = f"solutions/{kind}/{n:03d}.{ext}"
        (work / rel).write_bytes(code.encode("utf-8"))
        out.append(LockSolution(file=rel, index=index, language=judge_lang, sha256=_sha_text(code)))
    return out


def _dump_json(path: Path, obj: object) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(obj, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def extract(name: str, problem_id: str, data_dir: Path, *, problems_root: "Path | None" = None, files: "dict[str, tuple[str, str]] | None" = None) -> Path:
    """Trích bài `name` ra <data_dir>/work/<problem_id>/ (statement.md, tests/, solutions/, meta.json) và ghi
    <problems_root>/<problem_id>/source.lock.json. Chọn lời giải tất định theo seed = problem_id. Trả thư mục work."""
    if not _PROBLEM_ID.fullmatch(problem_id or ""):
        raise ValueError(f"problem id must look like p-0001, got {problem_id!r}")
    problems_root = paths.problems_root() if problems_root is None else Path(problems_root)
    split, path, row_index, file_sha = _locate(name, data_dir, files)
    rows = iter_problems(path, _EXTRACT_READ, batch_size=1)
    try:
        r = next(itertools.islice(rows, row_index, None))
    finally:
        rows.close()

    work = paths.work_dir(data_dir, problem_id)
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True)
    (work / "statement.md").write_bytes((r.get("description") or "").encode("utf-8"))
    test_shas: dict[str, str] = {}
    counts: dict[str, int] = {}
    for group, key in (("public", "public_tests"), ("private", "private_tests"), ("generated", "generated_tests")):
        test_shas.update(_write_tests(work, group, r.get(key)))
        counts[group] = _n(r.get(key))

    rng = random.Random(problem_id)  # seed chuỗi → băm sha512, tất định giữa các lần chạy / tiến trình
    ok_rows, bad_rows = _usable_solutions(r.get("solutions")), _usable_solutions(r.get("incorrect_solutions"))
    ok_chosen = _select(ok_rows, MAX_CORRECT, rng)
    bad_chosen = _select(bad_rows, MAX_INCORRECT, rng)
    correct = _write_solutions(work, "correct", ok_rows, ok_chosen)
    incorrect = _write_solutions(work, "incorrect", bad_rows, bad_chosen)
    ref_b = next((s.file for s in correct if s.language == "cpp17"), None)

    contest, index = r.get("cf_contest_id") or 0, r.get("cf_index") or ""
    meta = {
        "name": name, "problem_id": problem_id, "split": split,
        "cf_contest_id": contest, "cf_index": index, "cf_rating": r.get("cf_rating"), "cf_tags": list(r.get("cf_tags") or []),
        "time_limit_ms": _time_limit_ms(r.get("time_limit")), "memory_mb": _memory_mb(r.get("memory_limit_bytes")),
        "source_url": f"https://codeforces.com/contest/{contest}/problem/{index}" if contest and index else None,
        "input_file": r.get("input_file") or "", "output_file": r.get("output_file") or "",
        "tests": counts,
        "solutions": {
            "correct": {"source": len((r.get("solutions") or {}).get("language") or []), "usable": len(ok_rows), "selected": len(correct)},
            "incorrect": {"source": len((r.get("incorrect_solutions") or {}).get("language") or []), "usable": len(bad_rows), "selected": len(incorrect)},
        },
    }  # fmt: skip
    _dump_json(work / "meta.json", meta)
    meta_sha = hashlib.sha256((work / "meta.json").read_bytes()).hexdigest()  # khoá meta.json như mọi file nguồn khác (#29)

    lock = SourceLock(
        dataset=DATASET, revision=REVISION, license=LICENSE, split=split, file=path.name, file_sha256=file_sha, name=name, problem_id=problem_id,
        selection=Selection(seed=problem_id, max_correct=MAX_CORRECT, max_incorrect=MAX_INCORRECT),
        correct=correct, incorrect=incorrect, ref_b=ref_b, tests=dict(sorted(test_shas.items())), meta_sha256=meta_sha,
    )  # fmt: skip
    out_dir = problems_root / problem_id
    out_dir.mkdir(parents=True, exist_ok=True)
    _dump_json(out_dir / "source.lock.json", lock.model_dump(mode="json"))
    return work
