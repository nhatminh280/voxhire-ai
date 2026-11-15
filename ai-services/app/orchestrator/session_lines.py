"""Scripted lines of an AI-led session (SOW-03 §3.1, §3.4). No LLM.

Picked deterministically (rotation by count) so a replayed session says the
same words. The ids are what `say_line` effects carry, so the worker can
play pre-synthesised audio for them (SOW-09 D17).
"""

LINES: dict[str, dict[str, tuple[str, ...]]] = {
    "vi": {
        "are_you_done": ("Bạn đã trả lời xong chưa?", "Bạn có muốn bổ sung gì thêm không?"),
        "move_on_check": ("Nếu bạn đã xong, mình chuyển sang câu tiếp theo nhé?",),
        "reread_offer": ("Bạn có cần mình đọc lại câu hỏi không?",),
        "still_there": ("Bạn còn ở đó không?",),
        "rejoin": ("Chào mừng bạn quay lại, mình đọc lại câu hỏi nhé.",),
        "closing": ("Cảm ơn bạn đã tham gia buổi phỏng vấn. Buổi phỏng vấn đến đây là kết thúc.",),
    },
    "en": {
        "are_you_done": ("Have you finished your answer?", "Would you like to add anything?"),
        "move_on_check": ("If you're done, shall we move on to the next question?",),
        "reread_offer": ("Would you like me to read the question again?",),
        "still_there": ("Are you still there?",),
        "rejoin": ("Welcome back, let me read the question again.",),
        "closing": ("Thank you for your time. This is the end of the interview.",),
    },
}


def line(language: str, line_id: str, n: int = 0) -> str:
    variants = LINES.get(language, LINES["vi"])[line_id]
    return variants[n % len(variants)]
