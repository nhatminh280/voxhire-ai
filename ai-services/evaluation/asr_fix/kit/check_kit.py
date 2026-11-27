"""Kiểm tra bộ ghi âm: python3 check_kit.py (chạy trong hoặc ngoài thư mục kit). Thoát mã 1 nếu có lỗi."""
import json
import re
import sys
import unicodedata
from collections import Counter
from pathlib import Path

KIT = Path(__file__).resolve().parent
KINDS = {"term", "multi_term", "short", "negation", "trap", "long"}
NEG = ("không", "chưa", "chẳng", "chả", "đâu", "đừng")
REQUIRED = ("id", "text", "terms", "profile", "kind")
TRAP_WORDS = (["cát"], ["bản", "đồ"], ["nốt"], ["rát"])  # từ tiếng Việt nghe giống cache/pandas/Node/Rust
FILLERS = (["ừm"], ["à"], ["kiểu", "như"], ["thì"])  # ngập ngừng nói, tính vào văn bản chuẩn
LONG_WORDS = (60, 100)
LONG_TERMS = (4, 8)
MAX_FILLERS = 3


def norm(text: str) -> list[str]:
    """Giống evaluation/stt/normalize.py: NFC, chữ thường, bỏ dấu câu, giữ dấu thanh."""
    text = unicodedata.normalize("NFC", text).lower()
    text = "".join(c if unicodedata.category(c)[0] in "LNM" else " " for c in text if c not in "'’‘`")
    return text.split()


def has_run(seq: list[str], sub: list[str]) -> bool:
    return any(seq[i:i + len(sub)] == sub for i in range(len(seq) - len(sub) + 1))


def count_runs(seq: list[str], sub: list[str]) -> int:
    return sum(seq[i:i + len(sub)] == sub for i in range(len(seq) - len(sub) + 1))


def check_long(r: dict, n: int, errs: list[str]) -> None:
    """Câu trả lời dài: 60-100 chữ, 4-8 thuật ngữ khác nhau, có question, tối đa 3 chỗ ngập ngừng."""
    i, toks = r["id"], norm(r["text"])
    if not LONG_WORDS[0] <= n <= LONG_WORDS[1]:
        errs.append(f"{i}: {n} chữ ngoài {LONG_WORDS[0]}-{LONG_WORDS[1]}")
    if not str(r.get("question", "")).strip():
        errs.append(f"{i}: thiếu question")
    if len(set(r["terms"])) != len(r["terms"]) or not LONG_TERMS[0] <= len(r["terms"]) <= LONG_TERMS[1]:
        errs.append(f"{i}: cần {LONG_TERMS[0]}-{LONG_TERMS[1]} thuật ngữ khác nhau, có {len(r['terms'])}")
    fill = sum(count_runs(toks, f) for f in FILLERS)
    if fill > MAX_FILLERS:
        errs.append(f"{i}: {fill} chỗ ngập ngừng (ừm/à/kiểu như/thì), tối đa {MAX_FILLERS}")


def long_stats(rows: list[dict], errs: list[str]) -> None:
    """Bộ câu dài phải đủ 10 câu (2 mỗi hồ sơ) và đủ ca thử: phủ định, từ bẫy, số."""
    longs = [r for r in rows if r["kind"] == "long"]
    if not longs:
        return
    per = Counter(r["profile"] for r in longs)
    if len(longs) != 10 or any(per[p] != 2 for p in ("p01", "p02", "p03", "p04", "p05")):
        errs.append(f"câu dài: cần 10 câu, 2 mỗi hồ sơ p01-p05, hiện {dict(per)}")
    neg = [r["id"] for r in longs if any(w in norm(r["text"]) for w in NEG)]
    trap = [r["id"] for r in longs if any(has_run(norm(r["text"]), w) for w in TRAP_WORDS)]
    num = [r["id"] for r in longs if re.search(r"\d", r["text"])]
    for name, got, need in (("phủ định", neg, 3), ("từ bẫy", trap, 2), ("có số", num, 2)):
        if len(got) < need:
            errs.append(f"câu dài: cần >= {need} câu {name}, có {len(got)}")
    ws = [len(r["text"].split()) for r in longs]
    print(f"câu dài: {len(longs)} câu, {min(ws)}-{max(ws)} chữ | phủ định {len(neg)} {neg} | từ bẫy {len(trap)} {trap} | có số {len(num)} {num}")


def main() -> int:
    errs: list[str] = []
    rows = [json.loads(line) for line in (KIT / "cau-ghi-am.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    profiles = {p["id"]: p for p in json.loads((KIT / "profiles.json").read_text(encoding="utf-8"))}
    for r in rows:
        miss = [k for k in REQUIRED if k not in r]
        if miss:
            errs.append(f"{r.get('id', '?')}: thiếu trường {miss}")
    if any(k not in r for r in rows for k in REQUIRED):
        print("LỖI:", *errs, sep="\n  ")
        return 1
    ids_s = [r["id"] for r in rows if r["id"].startswith("s")]
    ids_l = [r["id"] for r in rows if r["id"].startswith("l")]
    if ids_s != [f"s{i:02d}" for i in range(1, len(ids_s) + 1)]:
        errs.append("id câu ngắn không liên tục s01..sNN")
    if ids_l != [f"l{i:02d}" for i in range(1, len(ids_l) + 1)]:
        errs.append("id câu dài không liên tục l01..lNN")
    if len(ids_s) + len(ids_l) != len(rows):
        errs.append("có id không bắt đầu bằng s hoặc l")
    used: dict[str, set[str]] = {p: set() for p in profiles}
    for r in rows:
        i, text, terms = r["id"], r["text"], r["terms"]
        if r["kind"] not in KINDS:
            errs.append(f"{i}: kind lạ {r['kind']}")
        if r["profile"] not in profiles:
            errs.append(f"{i}: profile lạ {r['profile']}")
        n = len(text.split())
        if r["kind"] == "long":
            check_long(r, n, errs)
        elif (r["kind"] == "short" and n > 8) or (r["kind"] != "short" and not 6 <= n <= 35):
            errs.append(f"{i}: {n} chữ ngoài giới hạn")
        elif "question" in r:
            errs.append(f"{i}: chỉ câu dài mới có trường question")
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
    long_stats(rows, errs)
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
        if not 0.60 <= cover <= 0.75:
            errs.append(f"{pid}: độ phủ từ vựng {cover:.0%} ngoài 60-75%")
    print("kind:", dict(Counter(r["kind"] for r in rows)), "| tổng", len(rows), "câu")
    print("LỖI:" if errs else "OK", *errs, sep="\n  " if errs else " ")
    return 1 if errs else 0


if __name__ == "__main__":
    sys.exit(main())
