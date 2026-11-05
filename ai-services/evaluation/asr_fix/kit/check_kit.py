"""Kiểm tra bộ ghi âm: python3 check_kit.py (chạy trong hoặc ngoài thư mục kit). Thoát mã 1 nếu có lỗi."""
import json
import re
import sys
import unicodedata
from collections import Counter
from pathlib import Path

KIT = Path(__file__).resolve().parent
KINDS = {"term", "multi_term", "short", "negation", "trap"}
NEG = ("không", "chưa", "chẳng", "chả", "đâu", "đừng")


def norm(text: str) -> list[str]:
    """Giống evaluation/stt/normalize.py: NFC, chữ thường, bỏ dấu câu, giữ dấu thanh."""
    text = unicodedata.normalize("NFC", text).lower()
    text = "".join(c if unicodedata.category(c)[0] in "LNM" else " " for c in text if c not in "'’‘`")
    return text.split()


def has_run(seq: list[str], sub: list[str]) -> bool:
    return any(seq[i:i + len(sub)] == sub for i in range(len(seq) - len(sub) + 1))


def main() -> int:
    errs: list[str] = []
    rows = [json.loads(line) for line in (KIT / "cau-ghi-am.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    profiles = {p["id"]: p for p in json.loads((KIT / "profiles.json").read_text(encoding="utf-8"))}
    if [r["id"] for r in rows] != [f"s{i:02d}" for i in range(1, len(rows) + 1)]:
        errs.append("id không liên tục s01..sNN")
    used: dict[str, set[str]] = {p: set() for p in profiles}
    for r in rows:
        i, text, terms = r["id"], r["text"], r["terms"]
        if r["kind"] not in KINDS:
            errs.append(f"{i}: kind lạ {r['kind']}")
        if r["profile"] not in profiles:
            errs.append(f"{i}: profile lạ {r['profile']}")
        n = len(text.split())
        if (r["kind"] == "short" and n > 8) or (r["kind"] != "short" and not 6 <= n <= 35):
            errs.append(f"{i}: {n} chữ ngoài giới hạn")
        for t in terms:
            if t not in text:
                errs.append(f"{i}: term '{t}' không có nguyên văn trong text")
            elif not has_run(norm(text), norm(t)):
                errs.append(f"{i}: term '{t}' không khớp sau chuẩn hoá")
        if r["kind"] == "term" and len(terms) != 1:
            errs.append(f"{i}: kind term phải có đúng 1 term")
        if r["kind"] == "multi_term" and len(terms) < 2:
            errs.append(f"{i}: kind multi_term phải có >= 2 term")
        if r["kind"] == "negation" and not any(w in norm(text) for w in NEG):
            errs.append(f"{i}: kind negation nhưng không có từ phủ định")
        used.get(r["profile"], set()).update(terms)
    for pid, p in profiles.items():
        blob = (p["jd_text"] + " " + json.dumps(p["cv_fields"], ensure_ascii=False)).lower()
        vocab = p["vocabulary_realistic"]
        for t in vocab:
            if t.lower() not in blob:
                errs.append(f"{pid}: '{t}' có trong từ vựng nhưng không có trong JD/CV")
        u = {t.lower() for t in used[pid]}
        extra = [t for t in vocab if t.lower() not in u]
        cover = sum(t.lower() in {v.lower() for v in vocab} for t in used[pid]) / max(1, len(used[pid]))
        print(f"{pid}: {len(used[pid])} thuật ngữ trong câu, {cover:.0%} có trong từ vựng, {len(extra)} thuật ngữ thừa")
        if len(extra) < 2:
            errs.append(f"{pid}: cần >= 2 thuật ngữ thừa")
    print("kind:", dict(Counter(r["kind"] for r in rows)), "| tổng", len(rows), "câu")
    print("LỖI:" if errs else "OK", *errs, sep="\n  " if errs else " ")
    return 1 if errs else 0


if __name__ == "__main__":
    sys.exit(main())
