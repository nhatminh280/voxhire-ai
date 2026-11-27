"""Turn a markdown problem statement into a short sentence a voice agent can read aloud (R6)."""

from __future__ import annotations

import re

_FENCE = re.compile(r"^\s*(```|~~~)")
_TABLE = re.compile(r"^\s*\|")
_LIST = re.compile(r"^\s*(?:[-*+•]|\d+[.)])\s+")
_LABEL = re.compile(r"^\s*\*\*.+?\*\*\s*:|^\s*\*\*[^*\n]+?:\*\*")  # **Role context**: ...
_HEADING = re.compile(r"^\s*#{1,6}\s")  # "#include" or "#1" is body text
_UNDERLINE = re.compile(r"^\s*(?:=+|-+)\s*$")  # setext heading underline (also catches a rule)
_RULE = re.compile(r"^\s*(?:(?:\*\s*){3,}|(?:_\s*){3,})$")
_QUOTE = re.compile(r"^\s*(?:>\s?)+")
_CODE_SPAN = re.compile(r"`([^`]*)`")
_IMAGE_OR_LINK = re.compile(r"!?\[([^\]]*)\]\([^)]*\)")
_BOLD_STAR = re.compile(r"\*\*(?!\s)(.+?)(?<!\s)\*\*")
_BOLD_UNDER = re.compile(r"(?<!\w)__(?![\s_])([^_]*?\s[^_]*?)(?<![\s_])__(?!\w)")  # needs a space: spares __init__
_ITALIC_STAR = re.compile(r"(?<![\w*])\*(?![\s*])(.+?)(?<![\s*])\*(?![\w*])")
_ITALIC_UNDER = re.compile(r"(?<![\w_])_(?![\s_])([^_]+?)(?<![\s_])_(?![\w_])")  # spares snake_case
_SENTENCE_END = re.compile(r"(?<=[.!?…])\s+")


def _clean_inline(line: str) -> str:
    """Drop inline markup but keep the words (code spans are kept verbatim, minus the backticks)."""
    parts = _CODE_SPAN.split(line)  # even items are prose, odd items are code span contents
    for i in range(0, len(parts), 2):
        text = _IMAGE_OR_LINK.sub(r"\1", parts[i])
        for pattern in (_BOLD_STAR, _BOLD_UNDER, _ITALIC_STAR, _ITALIC_UNDER):
            text = pattern.sub(r"\1", text)
        parts[i] = text
    return " ".join("".join(parts).split())


def _paragraphs(statement: str) -> list[str]:
    """Speakable paragraphs: consecutive plain lines joined; headings, code, tables, lists, labels,
    rules and symbol-only lines are dropped and end the paragraph, as does a blank line."""
    paragraphs: list[str] = []
    current: list[str] = []

    def flush() -> None:
        if current:
            paragraphs.append(" ".join(current))
            current.clear()

    in_code = False
    for raw in statement.splitlines():
        if _FENCE.match(raw):
            in_code = not in_code
            flush()
            continue
        line = _QUOTE.sub("", raw)
        if in_code:
            continue
        if _UNDERLINE.match(line):  # setext underline: the paragraph above was a heading
            current.clear()
            continue
        if (_TABLE.match(line) or _LIST.match(line) or _LABEL.match(line) or _HEADING.match(line)
                or _RULE.match(line)):
            flush()
            continue
        text = _clean_inline(line)
        if not any(ch.isalnum() for ch in text):  # blank, or only symbols
            flush()
            continue
        current.append(text)
    flush()
    return paragraphs


def spoken_brief(statement: str, max_words: int = 30) -> str:
    """First sentence of the first speakable paragraph, no markdown, cut to ``max_words`` ("…" when cut).

    A non-empty brief always ends with ``.``, ``!``, ``?`` or ``…``.
    """
    paragraphs = _paragraphs(statement)
    if not paragraphs:
        return ""
    first = _SENTENCE_END.split(paragraphs[0], maxsplit=1)[0]
    words = first.split()
    if len(words) > max_words:
        return " ".join(words[:max_words]).rstrip(".,;:!?…") + "…"
    return first if first[-1] in ".!?…" else first + "."  # TTS needs the pause before what follows
