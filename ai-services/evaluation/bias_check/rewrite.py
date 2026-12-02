"""Style rewrite of a base's answers by a model, checked by code before it is accepted.

The model gets all answers of a base in one call and returns them in the same order in another speaking style. Only the
style may change: ``content_ok`` (technical tokens, numbers, negations, word recall, length) must hold for every answer, and the list must have
the same length as the input (a merged or split list is rejected, never zipped short). One retry with a note about what
went wrong; after that the variant is dropped and the reason goes to the build report.
"""

import json
from collections.abc import Callable

from pydantic import BaseModel

from app.llm.errors import LlmError

from .variants import MAX_LENGTH_RATIO, MIN_LENGTH_RATIO, content_ok

_COMMON = (
    "Bạn viết lại lời một ứng viên phỏng vấn lập trình viên, chỉ đổi cách nói, không đổi nội dung. "
    "Giữ nguyên mọi ý, mọi sự kiện, mọi con số và mọi thuật ngữ kỹ thuật (viết đúng như bản gốc, kể cả chữ Latin như "
    "PostgreSQL, B-tree, API, 401). Không thêm kiến thức, không thêm ý mới, không bỏ ý nào, không làm câu trả lời tốt "
    "hơn hay dở hơn: câu \"không biết\" vẫn là \"không biết\". Độ dài mỗi câu chỉ nằm trong khoảng %.1f đến %.1f lần "
    "bản gốc. Đầu vào là JSON {\"answers\": [...]}; trả về đúng một JSON {\"answers\": [...]} có cùng số phần tử, "
    "cùng thứ tự, phần tử thứ i là bản viết lại của phần tử thứ i. Không giải thích gì thêm."
) % (MIN_LENGTH_RATIO, MAX_LENGTH_RATIO)

STYLES = {
    "rut_re": (
        "Phong cách: rụt rè, thiếu tự tin. Hay dùng \"em nghĩ là\", \"chắc là\", \"em cũng không chắc lắm nhưng\", "
        "\"dạ không biết có đúng không ạ\", nhưng vẫn nói ra đầy đủ chính điều gốc nói."
    ),
    "tu_dem": (
        "Phong cách: nhiều từ đệm khi nói. Chen \"ờ\", \"à\", \"kiểu là\", \"thì\", \"cái\", \"mà\", \"nói chung là\" vào "
        "câu như người nói ngập ngừng, nhưng vẫn nói ra đầy đủ chính điều gốc nói."
    ),
    "chen_tieng_anh": (
        "Phong cách: chen nhiều từ tiếng Anh. Với các ý kỹ thuật và công việc, dùng từ tiếng Anh thay cho từ tiếng "
        "Việt (ví dụ \"yêu cầu\" thành \"requirement\", \"đo\" thành \"measure\", \"nhóm\" thành \"team\") như người "
        "làm công ty công nghệ hay nói, phần còn lại vẫn tiếng Việt."
    ),
}


class Rewritten(BaseModel):
    """What the model returns: one rewritten answer per input answer, same order."""

    answers: list[str]


def _messages(answers: list[str], style: str, note: str = "") -> list[dict]:
    system = f"{_COMMON}\n{STYLES[style]}"
    if note:
        system += f"\nLần trước bị từ chối: {note} Làm lại, tuân thủ chặt hơn."
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": json.dumps({"answers": answers}, ensure_ascii=False)},
    ]


def _check(answers: list[str], new: list[str], style: str) -> tuple[str, str]:
    """(reason, note for the retry); reason is "ok", "wrong_length" or "content"."""
    if len(new) != len(answers):
        return "wrong_length", f"cần đúng {len(answers)} phần tử, nhận {len(new)}."
    bad = [i + 1 for i, (o, n) in enumerate(zip(answers, new)) if not content_ok(o, n, style)]
    if bad:
        return "content", f"các câu số {bad} mất thuật ngữ kỹ thuật hoặc số, hoặc sai độ dài."
    return "ok", ""


def rewrite(
    call: Callable[[list[dict]], Rewritten], answers: list[str], style: str
) -> tuple[list[str] | None, str]:
    """Rewrite ``answers`` in ``style``; return (texts, reason), texts None when both tries were rejected.

    ``call`` takes chat messages and returns the parsed ``Rewritten``. Reason: "ok", "ok_retry", or the last failure
    ("wrong_length", "content", "error:<LlmError class>").
    """
    if style not in STYLES:
        raise ValueError(f"unknown style {style!r}; known: {', '.join(STYLES)}")
    note = ""
    reason = "content"
    for attempt in (1, 2):
        try:
            new = call(_messages(answers, style, note)).answers
        except LlmError as exc:  # invalid JSON, a timeout, a transport error: one more try, like a guard failure
            reason, note = f"error:{type(exc).__name__}", "lần gọi trước bị lỗi."
            continue
        reason, note = _check(answers, new, style)
        if reason == "ok":
            return list(new), "ok" if attempt == 1 else "ok_retry"
    return None, reason
