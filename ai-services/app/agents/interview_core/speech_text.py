"""Turn a markdown problem statement into a short sentence a voice agent can read aloud (R6)."""

from __future__ import annotations

import re

_FENCE = re.compile(r"^\s*(```|~~~)")
_TABLE = re.compile(r"^\s*\|")
_LIST = re.compile(r"^\s*(?:[-*+•]|\d+[.)])\s+")
_LABEL = re.compile(r"^\s*(?:\*\*|__)[^*_\n]+?(?:\*\*|__)\s*:|^\s*(?:\*\*|__)[^*_\n]+?:\s*(?:\*\*|__)")
_HEADING = re.compile(r"^\s*#{1,6}\s*")
_IMAGE_OR_LINK = re.compile(r"!?\[([^\]]*)\]\([^)]*\)")
_EMPHASIS = re.compile(r"(\*\*|__)(.+?)\1|(?<![\w*])\*(?!\s)(.+?)(?<!\s)\*(?![\w*])")
_SENTENCE_END = re.compile(r"(?<=[.!?…])\s+")


def _clean_inline(line: str) -> str:
    """Drop inline markup but keep the words."""
    line = _IMAGE_OR_LINK.sub(r"\1", line).replace("`", "")
    line = _EMPHASIS.sub(lambda m: m.group(2) or m.group(3), line)
    return " ".join(line.split())


def _speakable_lines(statement: str) -> list[str]:
    """Plain lines worth reading: headings keep their words; code, tables, lists and ``**Label**:`` lines go."""
    lines: list[str] = []
    in_code = False
    for raw in statement.splitlines():
        if _FENCE.match(raw):
            in_code = not in_code
            continue
        if in_code or _TABLE.match(raw) or _LIST.match(raw) or _LABEL.match(raw):
            continue
        line = _clean_inline(_HEADING.sub("", raw))
        if line:
            lines.append(line if line[-1] in ".!?…:" else line + ".")
    return lines


def spoken_brief(statement: str, max_words: int = 30) -> str:
    """First sentence of the statement without markdown, cut to ``max_words`` (adds "…" when cut)."""
    lines = _speakable_lines(statement)
    if not lines:
        return ""
    first = _SENTENCE_END.split(lines[0], maxsplit=1)[0]
    words = first.split()
    if len(words) <= max_words:
        return first
    return " ".join(words[:max_words]).rstrip(".,;:!?…") + "…"
