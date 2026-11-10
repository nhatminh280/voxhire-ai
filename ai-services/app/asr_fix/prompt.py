"""Lớp 1 của lớp sửa lỗi ASR: prompt Whisper dựng từ từ vựng của buổi (giúp STT nghe đúng thuật ngữ ngay từ đầu)."""
from collections.abc import Sequence
from typing import Literal

PROMPT_BUDGET = 200  # token; Groq giới hạn prompt 224 token Whisper, chừa dư (như PROMPT_TOKEN_BUDGET của benchmark STT)
LIST_FRAME = "Phỏng vấn tuyển dụng IT. Thuật ngữ: {terms}."
NATURAL_FRAME = "Trong buổi phỏng vấn, ứng viên nói về {terms}."


def estimate_tokens(text: str) -> int:
    """Ước tính số token Whisper, thiên cao: 1 token mỗi 2 byte UTF-8 (Claude chọn: đo trên 5 hồ sơ kit, ≥ 1,23 lần
    số token thật)."""
    return len(text.encode("utf-8")) // 2 + 1


def _render(terms: Sequence[str], style: str) -> str:
    if style == "list":
        return LIST_FRAME.format(terms=", ".join(terms))
    if len(terms) == 1:
        joined = terms[0]
    else:
        joined = ", ".join(terms[:-1]) + " và " + terms[-1]
    return NATURAL_FRAME.format(terms=joined)


def build_whisper_prompt(terms: Sequence[str], style: Literal["list", "natural"], budget: int = PROMPT_BUDGET) -> str:
    """Prompt từ `terms` (theo thứ tự ưu tiên): thêm tham lam từng thuật ngữ khi prompt vẫn `estimate_tokens` ≤
    `budget` (thuật ngữ quá dài thì bỏ qua, thử thuật ngữ sau). Không có thuật ngữ nào vừa thì trả chuỗi rỗng."""
    if style not in ("list", "natural"):
        raise ValueError(f"style phải là 'list' hoặc 'natural', không phải {style!r}")
    used: list[str] = []
    for term in terms:
        term = term.strip()
        if term and estimate_tokens(_render(used + [term], style)) <= budget:
            used.append(term)
    return _render(used, style) if used else ""
