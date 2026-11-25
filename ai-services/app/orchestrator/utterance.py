"""R1: pure input gate: STT hallucinations (blocklist) and filler-only turns."""

from __future__ import annotations

import re
import unicodedata

from app.text_vi import fold, has_vietnamese_marks  # khớp cụm dùng chung, xem app/text_vi.py

# (Claude chọn) 5 cụm của benchmark STT + họ subscribe/theo dõi; chỉ cụm nhiều chữ, để "cảm ơn" thật không bị chặn
HALLUCINATIONS: tuple[str, ...] = (
    "hãy subscribe cho kênh",
    "hãy đăng ký kênh",
    "hãy đăng ký cho kênh",  # (Claude chọn) STT bịa, session m-ngan2 24/11: "Các bạn hãy đăng kí cho kênh lalaschool…"
    "nhớ đăng ký kênh",
    "nhấn đăng ký kênh",
    "đăng ký kênh của mình",
    "đăng ký kênh để ủng hộ",
    "đăng ký kênh để không bỏ lỡ",
    "ủng hộ kênh của mình",
    "like và đăng ký kênh",
    "bật chuông thông báo",
    "like và subscribe",
    "ghiền mì gõ",
    "để không bỏ lỡ những video",
    "cảm ơn các bạn đã theo dõi",
    "cảm ơn các bạn đã xem video",
    "hẹn gặp lại các bạn trong video",
    "chào và hẹn gặp lại",  # (Claude chọn) STT bịa lời chào kết, chạy thật 07/11
    "và hẹn gặp lại",  # (Claude chọn) "Cảm ơn các bạn đã theo dõi và hẹn gặp lại", buổi f2032b32
    # (Claude chọn) lời chào/kết video STT bịa, buổi 2faca128; "xin chào" trần vẫn là câu thật nên chỉ giữ cụm dài
    "xin chào tất cả các bạn",
    "hẹn gặp lại các bạn trong những video",
    "hẹn gặp lại trong những video",  # (Claude chọn) bỏ "tiếp theo" trần: "em sẽ làm trong những video tiếp theo" là câu thật
)

# (Claude chọn) câu bịa ngắn, buổi f2032b32; các câu này có thể nằm trong câu thật ("em hay nghe bài hát khi code")
# nên không dùng ngưỡng 60%: chỉ khớp khi toàn bộ lượt, bỏ dấu câu và tiểu từ, bằng đúng một mục
WHOLE_TURN_HALLUCINATIONS: tuple[str, ...] = (
    "amen",
    "bài hát",
    "và bài hát",
    "các bài học tiếp theo",
    "và các bài học tiếp theo",
    "xem phim này",  # (Claude chọn) buổi 2faca128; "các bạn" bị bỏ trước khi so nên mục không chứa nó
    "hẹn gặp lại",  # (Claude chọn) phát lại m-ngan2 đầu-cuối ngoại tuyến: quiet check đưa "Hẹn gặp lại." ra từ tiếng ồn
)

# (Claude chọn) S8: "Nhấn đăng ký kênh…" lọt buổi 04/11; tiểu từ không vào mẫu số (việc tồn Đợt 1)
PARTICLES: frozenset[str] = frozenset({"nhé", "nha", "nhá", "ạ"})
_PARTICLE_PAIRS: tuple[tuple[str, str], ...] = (("các", "bạn"),)

# (Claude chọn) tiếng đệm; "có/dạ/không/đâu" là câu trả lời thật nên không nằm đây
FILLERS: frozenset[str] = frozenset(
    {"à", "á", "ạ", "ơ", "ờ", "ờm", "ừ", "ừm", "hừm", "hm", "hmm", "um", "uhm", "uh", "ah", "eh", "k"}
)

_PUNCT = re.compile(r"[^\w\s]|_")


# (Claude chọn) cụm khớp phải phủ ít nhất 60% số chữ, để câu thật có chứa cụm không bị chặn
MIN_COVERAGE = 0.6


def words(text: str) -> list[str]:
    """Lower-case words of ``text``, punctuation dropped."""
    return _PUNCT.sub(" ", unicodedata.normalize("NFC", text).lower()).split()


def _canon(tokens: list[str]) -> list[str]:
    """(Claude chọn) "kí" và "ký" là một từ; chỉ đổi dạng có dấu, dạng bỏ dấu "ki" giữ nguyên."""
    return ["ký" if t == "kí" else t for t in tokens]


def is_hallucination(text: str) -> bool:
    """True when known STT-invented phrases match and cover >= MIN_COVERAGE of the non-particle words."""
    # Có dấu tiếng Việt thì khớp có dấu; không thì khớp bỏ dấu (như text_vi.contains_phrase)
    prep = (lambda t: t) if has_vietnamese_marks(text) else fold
    tokens = _canon(words(prep(text)))
    covered: set[int] = set()
    for phrase in HALLUCINATIONS:
        ptoks = _canon(words(prep(phrase)))
        for i in range(len(tokens) - len(ptoks) + 1):
            if tokens[i:i + len(ptoks)] == ptoks:
                covered.update(range(i, i + len(ptoks)))  # hợp các vị trí, cụm chồng nhau không đếm đôi
    # Tiểu từ so sau cùng phép bỏ dấu với câu; vị trí của chúng không vào tử số lẫn mẫu số
    particles = {prep(w) for w in PARTICLES}
    pairs = {tuple(prep(w) for w in pair) for pair in _PARTICLE_PAIRS}
    skip = {i for i, t in enumerate(tokens) if t in particles}
    for i in range(len(tokens) - 1):
        if (tokens[i], tokens[i + 1]) in pairs:
            skip.update((i, i + 1))
    # Cả lượt (bỏ tiểu từ) bằng đúng một mục của danh sách câu bịa ngắn, cùng quy tắc dấu với trên
    rest = [t for i, t in enumerate(tokens) if i not in skip]
    if rest and any(rest == words(prep(p)) for p in WHOLE_TURN_HALLUCINATIONS):
        return True
    kept = len(tokens) - len(skip)
    hits = len(covered - skip)
    if kept == 0:
        return bool(covered)
    return hits > 0 and hits >= MIN_COVERAGE * kept


def is_unclear(text: str) -> bool:
    """True when ``text`` has no word left, or only filler words."""
    return all(w in FILLERS for w in words(text))
