"""Tải danh sách từ tiếng Việt nhiều âm tiết từ Wiktionary (kaikki.org) lúc build image; không commit kết quả.

Chỉ thư viện chuẩn, không import `app` (chạy được trước khi app/ được chép vào image). Đọc giấy phép trên trang nguồn lúc
tải; khác bảng (CC BY-SA 4.0 kèm GFDL) thì thoát mã 1 và không ghi gì. Nguồn dự phòng hermitdave/FrequencyWords chỉ có
âm tiết đơn nên bị bộ lọc 2-4 âm tiết loại hết: không dùng ở đây (Claude chọn).

Dùng: python scripts/fetch_vi_words.py --out <thư mục>   ->  <thư mục>/vi_words.txt, <thư mục>/LICENSE-vi_words.txt
"""
import argparse
import datetime
import hashlib
import json
import os
import re
import sys
import tempfile
import unicodedata
import urllib.request
from pathlib import Path

DATA_URL = "https://kaikki.org/dictionary/Vietnamese/kaikki.org-dictionary-Vietnamese.jsonl"
# Hai trang cùng phải xác nhận giấy phép: kaikki (dữ liệu dẫn xuất) và Wiktionary (số phiên bản CC).
KAIKKI_LICENSE_URL = "https://kaikki.org/dictionary/index.html"
WIKTIONARY_LICENSE_URL = "https://en.wiktionary.org/wiki/Wiktionary:Copyrights"
MIN_SYLLABLES, MAX_SYLLABLES = 2, 4
# Danh sách mỏng là hướng không an toàn (ít cụm được nhận là tiếng Việt hơn): dưới ngưỡng này thì không ghi (Claude chọn).
# Bản hiện tại ~35 nghìn mục.
MIN_WORDS = 20_000
CREDIT_URL = "https://creativecommons.org/licenses/by-sa/4.0/"
TIMEOUT = 60
# Cụm ghép như "đốc công" thường chỉ nằm trong mục liên kết của từ gốc chứ không có mục riêng (Claude chọn: lấy cả các mục này,
# cùng nguồn, không tự thêm từ nào).
_LINK_KEYS = ("derived", "related", "synonyms", "antonyms", "hypernyms", "hyponyms", "coordinate_terms")
# Bảng chữ cái tiếng Việt: không có f, j, w, z (loại từ mượn nguyên dạng và chữ Hán/Nôm).
_VI_BASE = re.compile(r"[abcdeghiklmnopqrstuvxyd]+")


def _get(url: str):
    return urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "voxhire-fetch-vi-words"}),
                                  timeout=TIMEOUT)


def _page_text(url: str) -> str:
    with _get(url) as resp:
        html = resp.read().decode("utf-8", errors="replace")
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html))


def check_license() -> str:
    """Trả về tên giấy phép đã xác nhận trên trang nguồn; ném RuntimeError nếu khác bảng."""
    kaikki = _page_text(KAIKKI_LICENSE_URL)
    wikt = _page_text(WIKTIONARY_LICENSE_URL)
    ok = (re.search(r"CC[- ]BY[- ]SA", kaikki, re.I) and "GFDL" in kaikki
          and re.search(r"Attribution-ShareAlike 4\.0", wikt) and "GFDL" in wikt)
    if not ok:
        raise RuntimeError("license on source pages differs from CC BY-SA 4.0 + GFDL; nothing written")
    return "CC BY-SA 4.0 (dual-licensed with GFDL, as Wiktionary)"


def normalize(word: str) -> str | None:
    """NFC chữ thường nếu là 2-4 âm tiết toàn chữ cái Việt; nếu không trả None."""
    w = unicodedata.normalize("NFC", word).lower().strip()
    syllables = w.split(" ")
    if not MIN_SYLLABLES <= len(syllables) <= MAX_SYLLABLES:
        return None
    for s in syllables:
        # Bỏ dấu để kiểm chữ cái gốc; đ không phân rã nên đổi tay.
        base = "".join(c for c in unicodedata.normalize("NFD", s.replace("đ", "d")) if not unicodedata.combining(c))
        if not _VI_BASE.fullmatch(base):
            return None
    return w


def download(dest: Path) -> str:
    """Tải theo luồng về `dest`, trả sha256 của file nguồn (không nạp cả file vào bộ nhớ)."""
    digest = hashlib.sha256()
    with _get(DATA_URL) as resp, dest.open("wb") as f:
        while chunk := resp.read(1 << 20):
            digest.update(chunk)
            f.write(chunk)
    return digest.hexdigest()


def _candidates(entry: dict):
    """Từ khoá của mục và các từ trong danh sách liên kết (ở mức mục và mức nghĩa)."""
    yield entry.get("word", "")
    for holder in (entry, *entry.get("senses", ())):
        for key in _LINK_KEYS:
            for link in holder.get(key, ()):
                yield link.get("word", "")


def extract(src: Path) -> list[str]:
    """Đọc từng dòng jsonl, giữ mục lang_code == "vi" đạt bộ lọc; trả danh sách đã sắp xếp, không trùng."""
    out: set[str] = set()
    with src.open(encoding="utf-8") as f:
        for line in f:
            entry = json.loads(line)
            if entry.get("lang_code") != "vi":
                continue
            out.update(w for w in map(normalize, _candidates(entry)) if w)
    return sorted(out)


def _write_atomic(path: Path, text: str) -> None:
    """Ghi vào file tạm cùng thư mục rồi os.replace: lỗi giữa chừng không để lại file cụt."""
    tmp = path.with_name(path.name + ".tmp")
    try:
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def write_outputs(out: Path, words: list[str], sha: str, license_name: str) -> None:
    """Ghi LICENSE trước, danh sách sau cùng (danh sách không bao giờ tồn tại mà thiếu LICENSE)."""
    out.mkdir(parents=True, exist_ok=True)
    today = datetime.datetime.now(datetime.timezone.utc).date().isoformat()
    _write_atomic(out / "LICENSE-vi_words.txt",
        f"Source: {DATA_URL}\n"
        "Credit: Wiktionary contributors (https://en.wiktionary.org/), data extracted with Wiktextract "
        "(https://github.com/tatuylonen/wiktextract) and published by kaikki.org (https://kaikki.org/).\n"
        f"License: {license_name}\n"
        f"License URL: {CREDIT_URL}\n"
        f"License pages checked: {KAIKKI_LICENSE_URL} ; {WIKTIONARY_LICENSE_URL}\n"
        f"Downloaded: {today}\n"
        f"Source file sha256: {sha}\n"
        f"Filter: entries with lang_code == \"vi\" (headwords and their derived/related/synonym links), "
        f"{MIN_SYLLABLES}-{MAX_SYLLABLES} syllables, Vietnamese letters only, NFC lowercase.\n"
        "vi_words.txt là tác phẩm phái sinh theo CC BY-SA 4.0 (derivative work under CC BY-SA 4.0).\n")
    _write_atomic(out / "vi_words.txt", "\n".join(words) + "\n")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", required=True, type=Path, help="thư mục ghi vi_words.txt và LICENSE-vi_words.txt")
    args = ap.parse_args(argv)
    try:
        license_name = check_license()
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "kaikki.jsonl"
            sha = download(src)
            words = extract(src)
        if len(words) < MIN_WORDS:
            raise RuntimeError(f"only {len(words)} entries after filtering (< {MIN_WORDS}); nothing written")
        write_outputs(args.out, words, sha, license_name)
    except Exception as exc:  # mạng, giấy phép, dữ liệu hỏng, ghi lỗi: không để lại file cụt
        print(f"vi_words: failed ({type(exc).__name__}: {exc})", file=sys.stderr)
        return 1
    print(f"vi_words: {len(words)} entries -> {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
