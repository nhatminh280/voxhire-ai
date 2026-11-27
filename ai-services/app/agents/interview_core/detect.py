"""Keyword detection on the candidate's last words (hint request, company question, trick)."""

from __future__ import annotations

import re
import unicodedata

from app.agents.interview_core.text import contains_phrase, fold, has_vietnamese_marks
from app.orchestrator.utterance import words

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
# Trả lời câu "cần thêm thời gian hay chuyển câu?" (Claude chọn các danh sách và thứ tự)
NEGATED_MOVE_ON = ("chưa chuyển", "đừng chuyển", "khoan chuyển", "không chuyển câu", "không chuyển đâu")
STRONG_MOVE_ON = ("chuyển câu", "câu khác", "câu tiếp", "câu sau", "qua câu", "bỏ qua", "skip",
                  # (Claude chọn) STT nghe sai "chuyển câu", chạy thật 07/11
                  "kiển câu", "chiển câu", "chuyễn câu")
# Cụm rõ ràng, khớp ở đâu cũng được; "hàng đợi", "chờ xử lý", "suy nghĩ rằng" không nằm đây
NEED_TIME = ("thêm thời gian", "nghĩ thêm", "từ từ",
             "cho em suy nghĩ", "để em suy nghĩ", "cho mình suy nghĩ", "để mình suy nghĩ",
             "cho tôi suy nghĩ", "để tôi suy nghĩ",
             "đợi em", "chờ em", "đợi mình", "chờ mình", "đợi tôi", "chờ tôi", "đợi chút", "chờ chút")
# Từ yếu nằm trong câu trả lời thật ("em chịu trách nhiệm...", "hàng đợi") nên chỉ tính khi lời ngắn
WEAK_MOVE_ON = ("không biết", "không nhớ", "chịu", "next", "chuyển đi")
WEAK_NEED_TIME = ("chờ", "đợi", "suy nghĩ", "khoan")
# 4 chứ không phải 5: "message queue chờ xử lý" (5 chữ) phải là câu trả lời (Claude chọn)
WEAK_MAX_WORDS = 4
POLITE_PARTICLES = frozenset({"dạ", "ạ", "ơi", "nhé", "nha"})  # (Claude chọn) not counted toward WEAK_MAX_WORDS
# R2, R3: the candidate may not ask to skip, but "em không biết" is an answer (D1, D3). Only short replies count,
# so "em chuyển câu lệnh SQL cũ sang dùng ORM cho dễ đọc hơn" (13 words) stays a real answer.
# A1: "chưa dùng" answers an experience question ("Bạn đã dùng Redis chưa?"); it is not a knowledge gap, so it has its
# own list: the policy moves on at once, with no encouragement to guess and no re-ask (live run 24/11).
UNKNOWN = ("không biết", "chưa biết", "không rõ", "chưa rõ phần này", "chưa tìm hiểu", "chưa học", "không nhớ")
NO_EXPERIENCE = ("chưa dùng", "chưa từng dùng", "chưa sử dụng", "chưa từng sử dụng", "chưa làm cái này",
                 "chưa làm phần này", "chưa từng làm", "chưa có kinh nghiệm", "chưa được làm", "chưa dùng bao giờ")
# A1: a use word or a degree word OUTSIDE the matched phrase means the reply carries content ("em dùng rồi, chưa dùng
# cluster thôi", "chưa dùng nhiều lắm", "chưa dùng Redis, em dùng Memcached"): the normal path reads it (review 26/11)
# Final review M4: "đọc / tìm hiểu / học" outside the phrase is partial knowledge a follow-up can use ("em chưa dùng, em có
# đọc qua"), so the normal path reads it too
NO_EXPERIENCE_CONTENT = ("dùng", "sử dụng", "làm", "có kinh nghiệm", "rồi", "nhiều", "lắm", "chỉ", "toàn",
                         "đọc", "tìm hiểu", "học")
# Removed from the reply before that check, but never a trigger: the verb that belongs to "chưa có kinh nghiệm",
# "hoàn toàn" (completely) and "chỉ mục" (an index) are no content
NO_EXPERIENCE_STRIP = ("chưa có kinh nghiệm làm việc", "chưa có kinh nghiệm làm", "chưa có kinh nghiệm dùng",
                       "chưa có kinh nghiệm sử dụng", "hoàn toàn", "chỉ mục")
SHORT_MAX_WORDS = 8
# I1: "không biết" about the question itself, or hedged / carrying content, is not an admission: the model rephrases
UNKNOWN_ABOUT_QUESTION = ("câu hỏi", "hỏi gì", "hỏi phần nào", "hỏi về", "ý anh", "ý chị", "ý bạn",
                          "anh hỏi", "chị hỏi", "bạn hỏi",
                          # final review I2: an audio complaint is about hearing the question
                          "nghe không rõ", "nghe chưa rõ", "không nghe", "nghe không kịp", "nghe không được")
UNKNOWN_HEDGES = ("nhưng", "chắc", "có lẽ", "có thể", "hình như", "nghĩ là")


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
    if contains_phrase(text, NEGATED_MOVE_ON):
        return "need_time"
    if contains_phrase(text, STRONG_MOVE_ON):
        return "move_on"
    if contains_phrase(text, NEED_TIME):
        return "need_time"
    if sum(1 for w in words(text) if w not in POLITE_PARTICLES) <= WEAK_MAX_WORDS:
        if contains_phrase(text, WEAK_NEED_TIME):  # both kinds on a short reply: need_time wins (Claude chọn)
            return "need_time"
        if contains_phrase(text, WEAK_MOVE_ON):
            return "move_on"
    return ""


def _is_short(text: str) -> bool:
    return sum(1 for w in words(text) if w not in POLITE_PARTICLES) <= SHORT_MAX_WORDS


def asks_to_skip(text: str) -> bool:
    """A short, un-negated "chuyển câu" style request (the agent never grants it unprompted)."""
    return (contains_phrase(text, STRONG_MOVE_ON) and not contains_phrase(text, NEGATED_MOVE_ON)
            and _is_short(text))


def _short_admission(text: str, phrases: tuple[str, ...]) -> bool:
    """A short reply that holds one of ``phrases`` and is not a question, a hedge, a content answer or a denial."""
    if not contains_phrase(text, phrases) or not _is_short(text) or text.rstrip().endswith("?"):
        return False
    if contains_phrase(text, UNKNOWN_ABOUT_QUESTION) or contains_phrase(text, UNKNOWN_HEDGES):
        return False
    spoken = [w for w in words(text) if w not in POLITE_PARTICLES]
    return spoken[:2] != ["không", "phải"]  # "không phải em không biết đâu": a denial


def admits_unknown(text: str) -> bool:
    """A short "em không biết / chưa tìm hiểu" reply: an answer, and a minus signal for the competency."""
    return _short_admission(text, UNKNOWN)


def _without_phrases(text: str, phrases: tuple[str, ...]) -> str:
    """``text`` (lowercase; folded when it has no Vietnamese mark) with every matched phrase removed, longest first."""
    keep_marks = has_vietnamese_marks(text)
    rest = unicodedata.normalize("NFC", text).lower() if keep_marks else fold(text)
    for phrase in sorted(phrases, key=len, reverse=True):
        rest = re.sub(rf"(?<!\w){re.escape(phrase if keep_marks else fold(phrase))}(?!\w)", " ", rest)
    return rest


def no_experience(text: str) -> bool:
    """A1: a short "em chưa dùng / chưa từng làm" reply: a complete answer to an experience question (a minus
    signal too), with the same guards as ``admits_unknown``. A use or degree word outside the matched phrase
    ("em dùng rồi, chưa dùng cluster", "chưa dùng nhiều lắm") means the reply has content: not an admission."""
    if not _short_admission(text, NO_EXPERIENCE):
        return False
    return not contains_phrase(_without_phrases(text, NO_EXPERIENCE + NO_EXPERIENCE_STRIP), NO_EXPERIENCE_CONTENT)


# Q1: the candidate puts a short question back to the agent ("Bạn muốn tôi chia sẻ điều gì?"). Whisper often drops the
# "?", so a phrase counts too. Only short turns, and only phrases that are hard to say inside a real answer:
# "bạn muốn" needs a pronoun after it ("nếu bạn muốn nhanh thì..." is advice), and "là gì" / "là sao" count only at
# the end of the turn ("Overfitting là gì thì nó là..." is an answer). Review fix round 1 (Claude chọn).
ASK_BACK_MAX_WORDS = 25
ASK_BACK = ("bạn muốn mình", "bạn muốn em", "bạn muốn tôi", "bạn muốn tớ", "ý bạn là", "nghĩa là sao", "hỏi lại",
            "nói rõ hơn", "chia sẻ điều gì", "chia sẻ gì", "nói lại câu",
            # (Claude chọn) buổi f2032b32: "Bạn nhắc lại câu hỏi giúp mình" bị chuyển câu
            # bound to "câu hỏi": "em hiểu câu hỏi rồi, ..." / "em sẽ đọc lại câu lệnh SQL" are real answers
            "nhắc lại câu hỏi", "nhắc lại giúp", "nhắc lại được không", "lặp lại câu hỏi", "đọc lại câu hỏi",
            "chưa hiểu câu hỏi", "không hiểu câu hỏi", "chưa rõ câu hỏi", "không rõ câu hỏi", "nghe không rõ",
            "nghe chưa rõ")
ASK_BACK_ENDINGS = (("là", "gì"), ("là", "sao"))
ASK_BACK_TRAILING = frozenset({"ạ", "vậy", "thế", "nhỉ", "nhé"})


def _ends_with_question_words(text: str) -> bool:
    """Does the turn end with "là gì" / "là sao", once punctuation and ạ/vậy/thế/nhỉ/nhé are dropped?"""
    prep = (lambda w: w) if has_vietnamese_marks(text) else fold
    spoken = [prep(w) for w in words(text)]
    trailing = {prep(w) for w in ASK_BACK_TRAILING}
    while spoken and spoken[-1] in trailing:
        spoken.pop()
    return any(spoken[-2:] == [prep(a), prep(b)] for a, b in ASK_BACK_ENDINGS)


def asks_back(text: str) -> bool:
    """A short turn that asks the agent something back: it is not an answer, and the agent's reply is free."""
    if len(words(text)) > ASK_BACK_MAX_WORDS:
        return False
    return text.rstrip().endswith("?") or contains_phrase(text, ASK_BACK) or _ends_with_question_words(text)
