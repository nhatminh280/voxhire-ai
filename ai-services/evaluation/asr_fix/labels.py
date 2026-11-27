"""Nhãn thuật ngữ IT tay cho tập con tech-test (chỉ ở máy local) và cách chia tune/test.

    python evaluation/asr_fix/labels.py draft      # chọn 150 câu, ghi nháp vào data/techtest-terms.jsonl
    python evaluation/asr_fix/labels.py validate   # kiểm nhãn; thoát 1 nếu có lỗi

Nhãn `{"id","terms","checked"}`: `checked` chỉ đặt true sau khi người soát từng câu. File nhãn nằm trong `data/` (gitignore,
chữ tech-test là CC BY-NC 4.0, không commit).
"""
import argparse
import hashlib
import json
import random
import sys
from pathlib import Path
from typing import Literal

from manifests import ASR_FIX_DIR, STT_DIR, ascii_candidates, techtest_rows
from metrics import compact, join_terms, normalize

LABELS = ASR_FIX_DIR / "data" / "techtest-terms.jsonl"
MANIFEST = STT_DIR / "manifest.techtest.jsonl"


def pick_subset(rows: list[dict], n: int = 150, seed: int = 13) -> list[str]:
    """Id của tối đa n dòng có ứng viên ASCII, sắp theo id; mẫu ngẫu nhiên có seed, không phụ thuộc thứ tự `rows`."""
    cands = sorted(r["id"] for r in rows if ascii_candidates(r["text"]))
    if len(cands) <= n:
        return cands
    return sorted(random.Random(seed).sample(cands, n))


def draft(ids: list[str], rows: list[dict]) -> list[dict]:
    """Nháp nhãn: thuật ngữ = ứng viên ASCII của câu, chưa soát (`checked` false)."""
    by_id = {r["id"]: r for r in rows}
    return [{"id": i, "terms": ascii_candidates(by_id[i]["text"]), "checked": False} for i in ids]


def validate(labels: list[dict], rows: list[dict]) -> list[str]:
    """Danh sách lỗi (rỗng = hợp lệ): nhãn chưa soát, id lạ, thuật ngữ không có trong câu tham chiếu (sau khi ghép mảnh)."""
    by_id = {r["id"]: r for r in rows}
    errs: list[str] = []
    for lab in labels:
        lid = lab.get("id")
        if lab.get("checked") is not True:
            errs.append(f"{lid}: chưa soát (checked khác true)")
        if lid not in by_id:
            errs.append(f"{lid}: id không có trong bộ tech-test")
            continue
        for term in lab.get("terms", []):
            want = compact(term)
            toks = join_terms(normalize(by_id[lid]["text"]), [term]).split()
            if not want or want not in toks:
                errs.append(f"{lid}: thuật ngữ {term!r} không có trong câu tham chiếu")
    return errs


def split_of(row_id: str) -> Literal["tune", "test"]:
    """Chia theo id: byte cuối của sha256(id) chẵn -> `tune` (chỉnh ngưỡng), lẻ -> `test` (báo cáo) (Claude chọn)."""
    return "tune" if hashlib.sha256(row_id.encode("utf-8")).digest()[-1] % 2 == 0 else "test"


def _read(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=("draft", "validate"))
    ap.add_argument("--labels", type=Path, default=LABELS)
    ap.add_argument("--stt-manifest", type=Path, default=MANIFEST)
    ap.add_argument("--n", type=int, default=150)
    ap.add_argument("--force", action="store_true", help="draft: cho ghi đè file nhãn đã có")
    args = ap.parse_args(argv)
    rows = techtest_rows(args.stt_manifest, None)
    if args.cmd == "draft":
        if args.labels.exists() and not args.force:
            print(f"{args.labels} đã có; dùng --force để ghi đè (sẽ mất nhãn đã soát)", file=sys.stderr)
            return 1
        out = draft(pick_subset(rows, args.n), rows)
        args.labels.parent.mkdir(parents=True, exist_ok=True)
        args.labels.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in out), encoding="utf-8")
        print(f"{args.labels}: {len(out)} dòng nháp")
        return 0
    labels = _read(args.labels)
    errs = validate(labels, rows)
    for e in errs:
        print(e)
    print(f"{len(labels)} nhãn, {len(errs)} lỗi")
    return 1 if errs else 0


if __name__ == "__main__":
    raise SystemExit(main())
