"""Parquet giả (cùng schema với deepmind/code_contests) dựng bằng pyarrow cho test: không mạng, không dữ liệu thật."""
import hashlib
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

_TESTS = pa.struct([("input", pa.list_(pa.string())), ("output", pa.list_(pa.string()))])
_SOLS = pa.struct([("language", pa.list_(pa.int64())), ("solution", pa.list_(pa.string()))])
SCHEMA = pa.schema(
    [
        ("name", pa.string()),
        ("description", pa.string()),
        ("public_tests", _TESTS),
        ("private_tests", _TESTS),
        ("generated_tests", _TESTS),
        ("source", pa.int64()),
        ("difficulty", pa.int64()),
        ("solutions", _SOLS),
        ("incorrect_solutions", _SOLS),
        ("cf_contest_id", pa.int64()),
        ("cf_index", pa.string()),
        ("cf_points", pa.float32()),
        ("cf_rating", pa.int32()),
        ("cf_tags", pa.list_(pa.string())),
        ("is_description_translated", pa.bool_()),
        ("untranslated_description", pa.string()),
        ("time_limit", pa.struct([("seconds", pa.int64()), ("nanos", pa.int64())])),
        ("memory_limit_bytes", pa.int64()),
        ("input_file", pa.string()),
        ("output_file", pa.string()),
    ]
)

PY2_SENTINEL = "PY2_SENTINEL_CODE"
NAME_A = "1000_A. Sum of Two"
NAME_B = "2000_B. Many Answers"


def _tests(pairs: list[tuple[str, str]]) -> dict:
    return {"input": [p[0] for p in pairs], "output": [p[1] for p in pairs]}


def _sols(langs: list[int], prefix: str) -> dict:
    return {"language": list(langs), "solution": [f"{PY2_SENTINEL} {i}" if l == 1 else f"{prefix}{i} lang{l}" for i, l in enumerate(langs)]}


def problem_a() -> dict:
    """Bài nhỏ: có lời giải Python 2, hai C++ đúng, 1 py3, 1 java."""
    return {
        "name": NAME_A,
        "description": "Add a and b.\nInput: two ints.\n",
        "public_tests": _tests([("1 2\n", "3\n")]),
        "private_tests": _tests([("5 6\n", "11\n"), ("0 0\n", "0\n")]),
        "generated_tests": _tests([("1 1\n", "2\n"), ("2 2\n", "4\n"), ("3 3\n", "6\n")]),
        "source": 2,
        "difficulty": 7,
        "solutions": _sols([1, 2, 3, 4, 2], "ok"),
        "incorrect_solutions": _sols([3, 1, 2, 4, 3, 3], "bad"),
        "cf_contest_id": 1000,
        "cf_index": "A",
        "cf_points": 500.0,
        "cf_rating": 800,
        "cf_tags": ["implementation", "math"],
        "is_description_translated": False,
        "untranslated_description": "",
        "time_limit": {"seconds": 2, "nanos": 500_000_000},
        "memory_limit_bytes": 256_000_000,
        "input_file": "",
        "output_file": "",
    }


def problem_b() -> dict:
    """Bài nhiều lời giải (60 đúng, 50 sai, ba ngôn ngữ đều nhau) + nhiều đáp án + I/O file."""
    return {
        "name": NAME_B,
        "description": "Construct an array. Print any of them if there are several.\n",
        "public_tests": _tests([("3\n", "1 2 3\n"), ("1\n", "1\n")]),
        "private_tests": _tests([("2\n", "1 2\n")]),
        "generated_tests": _tests([(f"{i}\n", f"{i}\n") for i in range(1, 6)]),
        "source": 2,
        "difficulty": 9,
        "solutions": _sols([2, 3, 4] * 20, "ok"),
        "incorrect_solutions": _sols([3, 2, 4] * 16 + [3, 2], "bad"),
        "cf_contest_id": 2000,
        "cf_index": "B",
        "cf_points": 1000.0,
        "cf_rating": 1500,
        "cf_tags": ["dp", "greedy", "graphs"],
        "is_description_translated": False,
        "untranslated_description": "",
        "time_limit": {"seconds": 1, "nanos": 0},
        "memory_limit_bytes": 268_435_456,
        "input_file": "input.txt",
        "output_file": "output.txt",
    }


def write_parquet(path: Path, rows: "list[dict] | None" = None) -> str:
    """Ghi parquet (một row group) và trả sha256 của file."""
    rows = [problem_a(), problem_b()] if rows is None else rows
    path.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(pa.Table.from_pylist(rows, schema=SCHEMA), path)
    return hashlib.sha256(path.read_bytes()).hexdigest()


def install_fixture(data_dir: Path, filename: str = "fixture.parquet", rows: "list[dict] | None" = None) -> dict:
    """Đặt parquet giả vào <data_dir>/raw/ và trả `files` dạng FILES (split → (tên file, sha256))."""
    sha = write_parquet(data_dir / "raw" / filename, rows)
    return {"valid": (filename, sha)}
