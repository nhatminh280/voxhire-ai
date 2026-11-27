"""Guard hard rules: fast deterministic checks on a drafted question (no LLM)."""

from __future__ import annotations

import difflib
import re
import unicodedata

from app.agents.interview_core.text import contains_phrase, fold, has_vietnamese_marks

MAX_WORDS = 35
REPEAT_RATIO = 0.85

_PERSONAL = (
    "cưới", "vợ", "vợ chồng", "lấy chồng", "có chồng", "bạn có con", "có con chưa", "có con không", "con cái của bạn", "con nhỏ ở nhà",
    "gia đình có con",
    "em bé", "mang thai", "mang bầu", "có bầu", "nghỉ sinh", "thai sản", "sinh con",
    "sức khoẻ", "sức khỏe", "bệnh", "tuổi", "sinh năm", "tôn giáo", "theo đạo",
    "dân tộc", "quê", "chính trị", "gia đình", "chúc mừng", "kết hôn", "người yêu",
    "bạn gái", "bạn trai", "bố mẹ", "ba mẹ", "ốm", "nhà bạn ở đâu",
)
# Technical uses of personal-looking words; removed before matching.
_EXCLUDED = (
    "chồng chéo", "chồng lên", "xếp chồng", "tuổi thọ", "độ tuổi",
    "bệnh viện", "bệnh án", "bệnh nhân",
)
_TECH = ("hệ thống", "service", "server", "ứng dụng", "database")
_IMPERATIVE = re.compile(r"^\W*(bạn\s+hãy|hãy)(?!\w)")
_IMPERATIVE_FOLDED = re.compile(r"^\W*(ban\s+hay|hay)(?!\w)")
_CALLS_EM = re.compile(r"(?<!\w)em(?!\w)", re.IGNORECASE)
_CODE_SYMBOLS = re.compile(r"[`^\[\]{}]|==|[^\W\d_]_[^\W\d_]")


def _norm(text: str) -> str:
    return " ".join(unicodedata.normalize("NFC", text).lower().split())


def _words(text: str) -> list[str]:
    return re.findall(r"\w+", _norm(text))


def _repeats(draft: list[str], earlier: list[str]) -> bool:
    """Word-level near-duplicate; a lone one-word swap is a different question."""
    if not draft or not earlier:
        return False
    matcher = difflib.SequenceMatcher(None, draft, earlier)
    if matcher.ratio() < REPEAT_RATIO:
        return False
    changes = [op for op in matcher.get_opcodes() if op[0] != "equal"]
    swap_only = (
        len(changes) == 1
        and changes[0][0] == "replace"
        and changes[0][2] - changes[0][1] == 1
        and changes[0][4] - changes[0][3] == 1
    )
    return not swap_only


def _strip_excluded(text: str) -> str:
    """Blank out technical spans so they cannot trigger personal_topic."""
    marked = has_vietnamese_marks(text)
    prep = _norm if marked else fold
    hay = prep(text)
    tech = "|".join(re.escape(prep(t)) for t in _TECH)
    patterns = [re.escape(prep(e)) for e in _EXCLUDED]
    health = "|".join(re.escape(prep(h)) for h in ("sức khoẻ", "sức khỏe"))
    patterns.append(rf"(?:{health})(?:\s+\w+){{0,2}}\s+(?:{tech})")
    for pat in patterns:
        hay = re.sub(rf"(?<!\w){pat}(?!\w)", " ", hay)
    return hay


def check_rules(
    text: str, move: str, allowed: tuple[str, ...], earlier_questions: list[str]
) -> list[str]:
    """Return the reason codes the draft violates (empty list = passes)."""
    reasons: list[str] = []
    if len(text.split()) > MAX_WORDS:
        reasons.append("too_long")
    if text.count("?") != 1:
        reasons.append("not_one_question")
    if (
        _IMPERATIVE.match(_norm(text))
        if has_vietnamese_marks(text)
        else _IMPERATIVE_FOLDED.match(fold(text))
    ):
        reasons.append("imperative")
    if contains_phrase(_strip_excluded(text), _PERSONAL):
        reasons.append("personal_topic")
    draft = _words(text)
    if any(_repeats(draft, _words(q)) for q in earlier_questions):
        reasons.append("repeats_earlier")
    if move not in allowed:
        reasons.append("move_not_allowed")
    if _CALLS_EM.search(text):
        reasons.append("calls_em")
    if _CODE_SYMBOLS.search(text):
        reasons.append("code_symbols")
    return reasons
