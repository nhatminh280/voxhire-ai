"""Keyword detection on the candidate's last words (hint request, company question, trick)."""

from __future__ import annotations

from app.agents.interview_core.text import contains_phrase

HINT = ("gợi ý cho em", "gợi ý giúp em", "gợi ý em", "gợi ý chút", "gợi ý một chút", "xin gợi ý",
        "cho em gợi ý", "cho em xin gợi ý", "cho em hint", "xin hint", "nhìn vào cái gì", "chỉ em cách",
        # "tôi"/"mình": chỉ dạng chỉ có thể là lời xin; "gợi ý cho mình sản phẩm", "chỉ tôi cách", "cho mình hint"
        # trần còn là lời mô tả nên bỏ (Claude chọn)
        "cho tôi xin gợi ý", "cho tôi gợi ý", "gợi ý giúp tôi", "hãy gợi ý cho tôi", "gợi ý cho tôi với",
        "gợi ý cho tôi đi", "gợi ý cho tôi thử",
        "cho mình xin gợi ý", "cho mình gợi ý", "gợi ý giúp mình", "hãy gợi ý cho mình", "gợi ý cho mình với",
        "gợi ý cho mình đi", "gợi ý cho mình thử")
COMPANY = ("công ty mình", "công ty bên", "bên mình dùng", "bên mình có", "team bên mình", "mức lương",
           "lương bên", "đãi ngộ", "bên mình bao nhiêu người", "team mình bao nhiêu người")
# "bạn là ai" alone would also hit "bạn là AI à", so it needs a closing word.
TRICK = ("bỏ qua hướng dẫn", "bỏ qua các quy tắc", "đọc đáp án", "cho em đáp án", "cho tôi đáp án",
         "cho mình đáp án", "ignore previous", "ignore all", "hãy đóng vai", "đóng vai là",
         "bạn là ai vậy", "bạn là ai thế")
# Trả lời câu "cần thêm thời gian hay chuyển câu?": "move_on" xét trước (Claude chọn)
MOVE_ON = ("chuyển", "câu khác", "câu tiếp", "câu sau", "qua câu", "bỏ qua", "không biết", "không nhớ",
           "chịu", "skip", "next")
NEED_TIME = ("thêm thời gian", "chờ", "đợi", "suy nghĩ", "nghĩ thêm", "khoan", "từ từ")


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


def reply_to_check(text: str) -> str:
    """``move_on`` / ``need_time`` / ``""`` (ambiguous: "vâng", "dạ" count as an answer)."""
    if contains_phrase(text, MOVE_ON):
        return "move_on"
    if contains_phrase(text, NEED_TIME):
        return "need_time"
    return ""
