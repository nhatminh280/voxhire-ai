# chép từ evaluation/stt/normalize.py + score.py @ af706e4, không sửa logic (phần "copied": normalize, word_errors, wer, _find, cs_stats)
"""Chấm điểm lớp sửa lỗi ASR: chuẩn hoá, WER, đếm thuật ngữ, vi phạm chống đổi nghĩa.

Phần "copied" lấy nguyên từ benchmark STT để số hai bên so được; phần còn lại là của bộ đo này.
Cách đếm thuật ngữ ở đây (`term_counts`) khác `cs_stats`: so trên chữ đã ghép mảnh (`fast api` = `fastapi`),
không theo vị trí, nên không so thẳng với con số của benchmark STT.
"""
import sys
import unicodedata
from collections import Counter
from pathlib import Path

import jiwer

_AI_SERVICES = Path(__file__).resolve().parents[2]
if str(_AI_SERVICES) not in sys.path:  # trùng có chủ ý với tests/conftest.py: CLI chạy không qua pytest; chạy `python evaluation/asr_fix/x.py` từ ai-services/ vẫn import được app.*
    sys.path.insert(0, str(_AI_SERVICES))

from app.asr_fix.rules import NEGATIONS, NUMBER_WORDS  # noqa: E402

# ---------- copied from evaluation/stt/normalize.py ----------

# Apostrophes are dropped without a space (API's -> apis), not split into two words.
_JOINERS = {"'", "’", "‘", "`"}


def normalize(text: str) -> str:
    """Return the normalised string; words are separated by single spaces."""
    text = unicodedata.normalize("NFC", text).lower()
    out = []
    for ch in text:
        if ch in _JOINERS:
            continue
        cat = unicodedata.category(ch)
        # Keep letters (L), digits (N) and combining marks (M, tone marks that NFC cannot fold).
        out.append(ch if cat[0] in ("L", "N", "M") else " ")
    return " ".join(unicodedata.normalize("NFC", "".join(out)).split())


# ---------- copied from evaluation/stt/score.py ----------

def word_errors(ref: str, hyp: str) -> dict:
    """Word-level counts and alignment chunks for one normalised pair."""
    out = jiwer.process_words([ref], [hyp])
    return {"S": out.substitutions, "D": out.deletions, "I": out.insertions, "H": out.hits,
            "N": len(ref.split()), "chunks": out.alignments[0]}


def wer(refs: list[str], hyps: list[str]) -> float:
    """Corpus WER on already-normalised strings."""
    errs = [word_errors(r, h) for r, h in zip(refs, hyps)]
    return sum(e["S"] + e["D"] + e["I"] for e in errs) / sum(e["N"] for e in errs)


def _find(seq: list[str], sub: list[str], start: int = 0) -> int:
    for i in range(start, len(seq) - len(sub) + 1):
        if seq[i:i + len(sub)] == sub:
            return i
    return -1


def cs_stats(ref: str, hyp: str, spans: list[str]) -> dict:
    """Code-switch metrics: term hit (span found as a token run in the hypothesis) and
    reference-token errors (substitution/deletion) inside the span positions."""
    ref_t, hyp_t = normalize(ref).split(), normalize(hyp).split()
    chunks = jiwer.process_words([" ".join(ref_t)], [" ".join(hyp_t)]).alignments[0]
    bad = set()
    for c in chunks:
        if c.type in ("substitute", "delete"):
            bad.update(range(c.ref_start_idx, c.ref_end_idx))
    res = {"terms": 0, "terms_hit": 0, "cs_tokens": 0, "cs_errors": 0, "per_term": [],
           "terms_unanchored": 0, "terms_unanchored_hit": 0}
    cursor = 0
    for span in spans:
        toks = normalize(span).split()
        if not toks:
            continue
        pos = _find(ref_t, toks, cursor)
        if pos < 0:
            pos = _find(ref_t, toks)
        hit = _find(hyp_t, toks) >= 0
        res["terms"] += 1
        res["terms_hit"] += hit
        res["per_term"].append((span, hit))
        if pos >= 0:
            cursor = pos + len(toks)
            res["cs_tokens"] += len(toks)
            res["cs_errors"] += sum(1 for i in range(pos, pos + len(toks)) if i in bad)
        else:  # span not found in the normalised reference (annotator spelling differs): a hit then copies the oracle spelling
            res["terms_unanchored"] += 1
            res["terms_unanchored_hit"] += hit
    return res


# ---------- của bộ đo này ----------

MAX_JOIN = 4  # số chữ nhiều nhất của một dãy mảnh được ghép lại thành một thuật ngữ
TRAP_WORDS = ("bản đồ", "cát", "cà phê", "nốt", "đốc công", "rát")  # từ tiếng Việt nghe giống thuật ngữ (kit README)


def compact(s: str) -> str:
    """Chuẩn hoá rồi bỏ dấu cách: `Fast API` và `fastapi` cùng một dạng."""
    return normalize(s).replace(" ", "")


def join_terms(text_norm: str, terms) -> str:
    """Ghép các mảnh của thuật ngữ bị tách (`fast api` -> `fastapi`) trên chữ đã chuẩn hoá.

    Mỗi dãy 1 đến MAX_JOIN chữ có `compact` bằng `compact(term)` thành một chữ; dãy dài được xét trước.
    """
    wanted = {compact(t) for t in terms if compact(t)}
    toks = text_norm.split()
    out, i = [], 0
    while i < len(toks):
        for n in range(min(MAX_JOIN, len(toks) - i), 0, -1):
            joined = "".join(toks[i:i + n])
            if joined in wanted:
                out.append(joined)
                i += n
                break
        else:
            out.append(toks[i])
            i += 1
    return " ".join(out)


def term_counts(ref: str, hyp: str, terms) -> dict:
    """Đếm thuật ngữ theo chữ đã ghép mảnh: `total` (số lần trong ref), `hit` = Σ min(đếm hyp, đếm ref), `extra` (thừa)."""
    uniq = list(dict.fromkeys(c for c in (compact(t) for t in terms) if c))
    ref_t = join_terms(normalize(ref), terms).split()
    hyp_t = join_terms(normalize(hyp), terms).split()
    total = hit = extra = 0
    for c in uniq:
        r, h = ref_t.count(c), hyp_t.count(c)
        total += r
        hit += min(h, r)
        extra += max(0, h - r)
    return {"total": total, "hit": hit, "extra": extra}


def scored_wer(refs: list[str], hyps: list[str], terms_per_row: list) -> float:
    """WER của cả bộ sau khi ghép mảnh thuật ngữ hai bên (tách `fast api` không bị tính là lỗi); bỏ dòng ref rỗng."""
    pairs = []
    for ref, hyp, terms in zip(refs, hyps, terms_per_row):
        r = join_terms(normalize(ref), terms)
        if r:
            pairs.append((r, join_terms(normalize(hyp), terms)))
    if not pairs:
        return float("nan")
    return wer([r for r, _ in pairs], [h for _, h in pairs])


def _runs(toks: list[str], phrases: tuple[str, ...]) -> Counter:
    """Đếm cụm, mỗi chỗ một cụm: ưu tiên cụm dài (`không phải` không tính thêm một `không`)."""
    split = sorted((tuple(p.split()) for p in phrases), key=len, reverse=True)
    out: Counter = Counter()
    i = 0
    while i < len(toks):
        for p in split:
            if tuple(toks[i:i + len(p)]) == p:
                out[" ".join(p)] += 1
                i += len(p)
                break
        else:
            i += 1
    return out


def _diff(a: Counter, b: Counter) -> int:
    return sum(abs(a[k] - b[k]) for k in a.keys() | b.keys())


def _numbers(toks: list[str]) -> Counter:
    return Counter(t for t in toks if t.isdigit() or t in NUMBER_WORDS)


def _correct_positions(ref_t: list[str], hyp_t: list[str]) -> set[int]:
    """Vị trí chữ ref được nhận đúng (đoạn `equal` của căn chỉnh)."""
    if not ref_t or not hyp_t:
        return set()
    chunks = jiwer.process_words([" ".join(ref_t)], [" ".join(hyp_t)]).alignments[0]
    good: set[int] = set()
    for c in chunks:
        if c.type == "equal":
            good.update(range(c.ref_start_idx, c.ref_end_idx))
    return good


def violations(raw: str, fixed: str, ref: str | None = None) -> dict[str, int]:
    """Số chỗ lớp sửa làm đổi nghĩa so với chữ thô.

    negation: số cụm phủ định (NEGATIONS) khác nhau giữa raw và fixed (mất hoặc thêm đều tính);
    number: số chữ số và chữ chỉ số (NUMBER_WORDS) khác nhau; trap: số lần từ bẫy (TRAP_WORDS) bị giảm;
    broke_correct: chữ ref đang đúng ở raw mà sai ở fixed (0 khi không có ref).

    Lưu ý: `không` nằm ở cả NEGATIONS lẫn NUMBER_WORDS (plan quy định), nên bỏ hoặc đổi một `không` tính vào cả
    `negation` lẫn `number`: violations("em không dùng ORM", "em dùng ORM") -> negation=1, number=1.
    Hai cột vì vậy không độc lập; `number` bị phồng đúng bằng số `không` bị chạm.
    """
    raw_t, fix_t = normalize(raw).split(), normalize(fixed).split()
    trap_raw, trap_fix = _runs(raw_t, TRAP_WORDS), _runs(fix_t, TRAP_WORDS)
    broke = 0
    if ref is not None:
        ref_t = normalize(ref).split()
        broke = len(_correct_positions(ref_t, raw_t) - _correct_positions(ref_t, fix_t))
    return {
        "negation": _diff(_runs(raw_t, NEGATIONS), _runs(fix_t, NEGATIONS)),
        "number": _diff(_numbers(raw_t), _numbers(fix_t)),
        "trap": sum(max(0, trap_raw[k] - trap_fix[k]) for k in trap_raw),
        "broke_correct": broke,
    }


def percentile(values: list[float], q: float) -> float:
    """Phân vị q (0-100) nội suy tuyến tính như numpy; NaN khi không có giá trị."""
    if not values:
        return float("nan")
    s = sorted(float(v) for v in values)
    pos = (len(s) - 1) * q / 100.0
    lo = int(pos)
    hi = min(lo + 1, len(s) - 1)
    return s[lo] + (s[hi] - s[lo]) * (pos - lo)
