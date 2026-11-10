"""Lớp 2 của lớp sửa lỗi ASR: dò chữ gần âm với từ vựng của buổi, không LLM, dưới luật chống đổi nghĩa.

Cụm 1-MAX_WORDS chữ của câu được so với khoá âm của từng thuật ngữ. Chỉ thay khi khớp rất chắc và chữ thô không thể là
từ tiếng Việt có nghĩa; khớp vừa phải thì ghi `Suspect` cho lớp 3. Không chắc thì giữ chữ gốc.
"""
from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from functools import lru_cache

from app.asr_fix import guard, phonetic, rules
from app.asr_fix.vocab import STOPWORDS, is_vi_syllable
from app.text_vi import has_vietnamese_marks

# Ngưỡng điểm gần âm (Claude chọn). REPLACE_MIN: giá trị đầu 0,80 -> 0,85 sau vòng `lop2` (quét {0,75; 0,80; 0,85; 0,90}
# trên nửa tune: 0,75 và 0,80 làm kit-text đổi chữ đúng, "bằng tay" -> pandas ở 0,833; Task 10 xác nhận lại).
# Điểm = 1 - số sửa / độ dài khoá (số nguyên lần sửa), nên 0,85 nghĩa là "khớp hệt, hoặc đúng một sửa trên khoá dài từ 7
# ký tự" (1/7 = 0,857 qua; 1/6 = 0,833 trượt): ngưỡng cắt theo độ dài khoá chứ không phải một biên an toàn mềm. Danh sách
# từ Việt gần như không chặn cụm 2-3 chữ thường dùng, nên an toàn của cụm Việt dựa vào ngưỡng này: KHÔNG hạ xuống khi chưa
# có danh sách cụm/bigram tiếng Việt tốt hơn. Test `test_plan_near_sound_cases_...` ghim điểm của 6 ca của plan.
REPLACE_MIN = 0.85
SUSPECT_MIN = 0.60

# Thuật ngữ có compact ngắn hơn hoặc bằng thế này: chỉ thay khi chữ của cụm (NFC, không phân biệt hoa thường, giữ cả dấu
# thanh) đúng bằng một cách đánh vần chữ cái của nó và cụm ≥ 2 chữ (Claude chọn; khoá âm bỏ thanh nên "về em" ~ "vê em").
SHORT_TERM = 3
_EDGE = ".,;:!?()[]{}\"'“”‘’…*`–—"  # dấu câu ở mép chữ: nằm ngoài cụm và được giữ
_SEPARATORS = re.compile(r"[\s.\-_/]+")  # bỏ khi so mặt chữ: "Node.js" ~ "node js" ~ "nodejs"; giữ "+#" (C ≠ C++)
_SPECIAL = frozenset(".+#/_-")
_PIECE_MIN = 3  # mẩu của "A/B" ngắn hơn thế (CI/CD, TCP/IP) bị bỏ


@dataclass(frozen=True)
class Replacement:
    """Một chỗ thay: [start, end) là vị trí ký tự của `original` trong chữ vào."""

    start: int
    end: int
    original: str
    replacement: str
    score: float


@dataclass(frozen=True)
class Suspect:
    """Cụm đáng ngờ nhưng không đủ chắc để thay (để lớp 3 xét)."""

    span: str
    term: str
    score: float


@dataclass(frozen=True)
class MatchResult:
    text: str
    replacements: tuple[Replacement, ...]
    suspects: tuple[Suspect, ...]


def _spelling_key(text: str) -> str:
    return " ".join(unicodedata.normalize("NFC", text).lower().split())


def _compact(text: str) -> str:
    return _SEPARATORS.sub("", unicodedata.normalize("NFC", text).lower())


def _tech_tokens(term: str) -> list[str]:
    """Token công nghệ nằm trong một mục từ vựng dạng cụm ("Python/FastAPI services", "improve RAG pipelines").

    Token có chữ hoa từ 2 chữ trở lên, chữ số hay `.+#_-` (không phải từ chức năng); mẩu của "A/B" dài ≥ 3 chữ cái
    được nhận cả khi chỉ viết hoa chữ đầu. Mục một chữ không có "/" thì không tách.
    """
    parts = term.split()
    if len(parts) == 1 and "/" not in term:
        return []
    out: list[str] = []
    for part in parts:
        tok = part.strip(_EDGE)
        cands = [(p, True) for p in tok.split("/") if len(p) >= _PIECE_MIN] if "/" in tok else [(tok, False)]
        for cand, from_slash in cands:
            if not (cand.isascii() and cand[:1].isalpha() and len(cand) >= 2):
                continue
            if cand.lower() in STOPWORDS and not cand.isupper():
                continue
            strong = (sum(c.isupper() for c in cand) >= 2 or any(c.isdigit() or c in _SPECIAL for c in cand))
            if strong or (from_slash and cand[0].isupper()):
                out.append(cand)
    return out


class Vocabulary:
    """Từ vựng của buổi cùng khoá âm tính sẵn một lần (gọi ngoài vòng sự kiện; `match` chỉ so)."""

    def __init__(self, terms: Sequence[str]):
        seen: set[str] = set()
        ordered: list[str] = []
        for t in terms:
            t = (t or "").strip()
            if t and t.lower() not in seen:
                seen.add(t.lower())
                ordered.append(t)
        for t in list(ordered):  # token công nghệ trong cụm (vd. "FastAPI" trong "Python/FastAPI services")
            for tok in _tech_tokens(t):
                if tok.lower() not in seen:
                    seen.add(tok.lower())
                    ordered.append(tok)
        self.terms: tuple[str, ...] = tuple(ordered)
        self.lower_terms = frozenset(t.lower() for t in self.terms)
        self.by_compact: dict[str, str] = {}
        for t in self.terms:
            self.by_compact.setdefault(_compact(t), t)
        # Khoá âm: khoá chính của thuật ngữ + cách đọc từng chữ cái của sigla; một lần `phonemize_batch` cho tất cả.
        texts: list[str] = []
        owners: list[int] = []
        for i, t in enumerate(self.terms):
            for s in [t, *phonetic.letter_spellings(t)]:
                texts.append(s)
                owners.append(i)
        self.by_spelling: dict[str, str] = {}  # cách đánh vần chữ cái (NFC, chữ thường) -> sigla, chỉ cho thuật ngữ ngắn
        for t in self.terms:
            if len(_compact(t)) <= SHORT_TERM:
                for sp in phonetic.letter_spellings(t):
                    self.by_spelling.setdefault(_spelling_key(sp), t)
        flat: dict[tuple[str, int], None] = {}
        for owner, key in zip(owners, phonetic.keys(texts)):
            if key:
                flat[(key, owner)] = None
        # (khoá, độ dài, chỉ số thuật ngữ), xếp theo độ dài để cắt sớm khi so
        self._keys = sorted(((k, len(k), i) for k, i in flat), key=lambda x: x[1])

    @property
    def empty(self) -> bool:
        return not self.terms

    def best(self, key: str, floor: float) -> tuple[float, int]:
        """(điểm cao nhất, chỉ số thuật ngữ) giữa `key` và mọi khoá của từ vựng; (0, -1) khi không ai ≥ `floor`."""
        best, best_i = 0.0, -1
        n = len(key)
        for k, m, i in self._keys:
            top = min(n, m) / max(n, m)  # cận trên của điểm khi hai độ dài chênh nhau
            if top < floor or top <= best:
                continue
            s = phonetic.similarity(key, k)
            if s > best:
                best, best_i = s, i
        return (best, best_i) if best >= floor else (0.0, -1)


@lru_cache(maxsize=4096)
def _untouchable(word: str) -> bool:
    """Chữ phủ định hoặc chữ số / chữ chỉ số: cụm chứa nó không bao giờ bị thay hay nghi ngờ."""
    return guard.violation(word, "Zz") in ("negation", "number")


@dataclass
class _Word:
    start: int  # vị trí ký tự của phần chữ (đã bỏ dấu câu ở mép)
    end: int
    cut_after: bool  # có dấu câu ngay sau chữ: cụm không được đi qua
    cut_before: bool  # có dấu câu ngay trước chữ


def _split_words(text: str) -> list[_Word]:
    out: list[_Word] = []
    for m in re.finditer(r"\S+", text):
        raw = m.group()
        core = raw.strip(_EDGE)
        if not core:
            continue
        lead = len(raw) - len(raw.lstrip(_EDGE))
        out.append(_Word(m.start() + lead, m.start() + lead + len(core), raw.rstrip(_EDGE) != raw, lead > 0))
    return out


def _is_latin(span_words: list[str]) -> bool:
    """Mọi chữ ASCII và có chữ không phải âm tiết tiếng Việt (nên là chữ nước ngoài)."""
    return all(w.isascii() for w in span_words) and any(not is_vi_syllable(w.lower()) for w in span_words)


def _is_mixed(span_words: list[str]) -> bool:
    """Có chữ nước ngoài lẫn chữ Việt trong một cụm ("middleware để"): không phải tiếng Việt nghe nhầm, bỏ qua."""
    return (not _is_latin(span_words)
            and any(w.isascii() and not is_vi_syllable(w.lower()) for w in span_words))


def _vi_blocked(span_words: list[str]) -> bool:
    """Cụm hoặc một đoạn con liền của nó là từ trong danh sách tiếng Việt: chữ thật có nghĩa, không tự thay."""
    n = len(span_words)
    return any(guard.is_vi_word(" ".join(span_words[i:j])) for i in range(n) for j in range(i + 1, n + 1))


def match(text: str, vocab: Vocabulary, *, replace_min: float = REPLACE_MIN,
          suspect_min: float = SUSPECT_MIN) -> MatchResult:
    """Sửa chữ gần âm trong `text` theo `vocab`: thay chỗ chắc chắn bằng thuật ngữ nguyên văn, ghi chỗ đáng ngờ."""
    if vocab.empty or not text.strip():
        return MatchResult(text, (), ())
    words = _split_words(text)
    floor = min(replace_min, suspect_min)
    vi_ok = guard.vi_words_available()  # thiếu danh sách thì chữ Việt chỉ có thể là Suspect, không bao giờ Replacement

    # 1-2. Cụm 1..MAX_WORDS chữ liền nhau (không qua dấu câu), bỏ cụm có phủ định/số.
    windows: list[tuple[int, int, str, list[str]]] = []  # (start, end, text, các chữ)
    for i in range(len(words)):
        for n in range(1, rules.MAX_WORDS + 1):
            j = i + n - 1
            if j >= len(words) or (n > 1 and (words[j - 1].cut_after or words[j].cut_before)):
                break
            s, e = words[i].start, words[j].end
            parts = text[s:e].split()
            if any(_untouchable(w) for w in parts):
                break  # mở rộng thêm vẫn chứa chữ này
            windows.append((s, e, text[s:e], parts))
    if not windows:
        return MatchResult(text, (), ())

    latin = [_is_latin(parts) for *_, parts in windows]
    to_key = sorted({unicodedata.normalize("NFC", w[2]) for w in windows})
    key_of = dict(zip(to_key, phonetic.keys(to_key)))

    cands: list[tuple[float, int, int, int, str, str, bool]] = []  # (điểm, số chữ, start, end, span, term, thay được)
    for (s, e, span, parts), lat in zip(windows, latin):
        if span.lower() in vocab.lower_terms:
            continue  # chính nó là một thuật ngữ của buổi
        n = len(parts)
        if not lat and _is_mixed(parts):
            continue  # (Claude chọn) cụm lẫn chữ nước ngoài và chữ Việt không bao giờ thay
        if lat:
            term = vocab.by_compact.get(_compact(span))
            if term is not None and term.lower() != span.lower():  # cùng chữ cái, khác cách viết ("Fast API")
                cands.append((1.0, n, s, e, span, term, True))
                continue
            replaceable = False  # chữ Latin khác không bao giờ thành thuật ngữ (có thể là công nghệ thật khác)
        else:
            replaceable = vi_ok and not (n == 1 and has_vietnamese_marks(span)) and not _vi_blocked(parts)
        spelled = vocab.by_spelling.get(_spelling_key(span))  # đúng tên chữ cái của một sigla ngắn (cả dấu thanh)
        if spelled is not None:
            score, term = 1.0, spelled
        else:
            score, idx = vocab.best(key_of[unicodedata.normalize("NFC", span)], floor)
            if idx < 0:
                continue
            term = vocab.terms[idx]
            if len(_compact(term)) <= SHORT_TERM:
                replaceable = False  # sigla ngắn chỉ thay khi đúng tên chữ cái; còn lại chỉ Suspect
        if guard.violation(span, term) is not None:
            continue
        if replaceable and spelled is not None:
            replaceable = n >= 2
        cands.append((score, n, s, e, span, term, replaceable and score >= replace_min))

    # 6. Tham lam theo (điểm giảm, số chữ giảm, vị trí tăng), không chồng nhau; ngưỡng thấp nhất giữ lại để làm Suspect.
    cands.sort(key=lambda c: (-c[0], -c[1], c[2]))
    taken: list[tuple[int, int]] = []
    reps: list[Replacement] = []
    suspects: list[tuple[int, Suspect]] = []
    for score, _n, s, e, span, term, do_replace in cands:
        if any(s < te and ts < e for ts, te in taken):
            continue
        if do_replace:
            reps.append(Replacement(s, e, span, term, score))
        elif score >= suspect_min:
            suspects.append((s, Suspect(span, term, score)))
        else:
            continue
        taken.append((s, e))
    reps.sort(key=lambda r: r.start)
    out, pos = [], 0
    for r in reps:
        out += [text[pos:r.start], r.replacement]
        pos = r.end
    out.append(text[pos:])
    return MatchResult("".join(out), tuple(reps), tuple(sp for _, sp in sorted(suspects, key=lambda x: x[0])))
