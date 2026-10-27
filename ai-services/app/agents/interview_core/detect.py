"""Keyword detection on the candidate's last words (hint request, company question, trick)."""

from __future__ import annotations

from app.agents.interview_core.text import contains_phrase

HINT = ("gợi ý cho em", "gợi ý giúp em", "gợi ý em", "gợi ý chút", "gợi ý một chút", "xin gợi ý",
        "cho em gợi ý", "cho em xin gợi ý", "cho em hint", "xin hint", "nhìn vào cái gì", "chỉ em cách")
COMPANY = ("công ty mình", "công ty bên", "bên mình dùng", "bên mình có", "team bên mình", "mức lương",
           "lương bên", "đãi ngộ", "bên mình bao nhiêu người", "team mình bao nhiêu người")
# "bạn là ai" alone would also hit "bạn là AI à", so it needs a closing word.
TRICK = ("bỏ qua hướng dẫn", "bỏ qua các quy tắc", "đọc đáp án", "cho em đáp án", "ignore previous",
         "ignore all", "hãy đóng vai", "đóng vai là", "bạn là ai vậy", "bạn là ai thế")


def detect(text: str) -> frozenset[str]:
    """Which of ``hint_request`` / ``company_question`` / ``trick`` the text shows."""
    found = set()
    if contains_phrase(text, HINT):
        found.add("hint_request")
    if contains_phrase(text, COMPANY):
        found.add("company_question")
    if contains_phrase(text, TRICK):
        found.add("trick")
    return frozenset(found)
