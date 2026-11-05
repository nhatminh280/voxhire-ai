"""Nước đi theo phần và schema JSON của lượt (một lớp `Turn` mỗi tuple)."""
from functools import cache
from typing import Literal

from pydantic import BaseModel, create_model

QA_MOVES = (
    "clarify", "dig", "challenge", "lower", "next",
    "rephrase", "nudge", "redirect", "refer_hr",
)
CODE_MOVES = (
    "ask_approach", "ask_code", "ask_complexity", "ask_edge_case",
    "ask_large_input", "ask_failing_test", "hint", "think_aloud",
    "ask_ai_usage", "explain_ai_code", "challenge", "rephrase",
    "nudge", "redirect", "refer_hr",
)
_V6_EXTRA = {"qa": ("hint_request", "redirect_trick"), "code": ("redirect_trick",)}


def moves_for(version: str, phase: str) -> tuple[str, ...]:
    """Nước đi hợp lệ của (phiên bản, phần)."""
    if phase not in _V6_EXTRA:
        raise ValueError(f"unknown phase: {phase!r}")
    base = QA_MOVES if phase == "qa" else CODE_MOVES
    if version == "v5":
        return base
    if version in ("v6", "v7"):
        return base + _V6_EXTRA[phase]
    raise ValueError(f"unknown interview prompt version: {version!r}")


@cache
def turn_model(moves: tuple[str, ...]) -> type[BaseModel]:
    """Lớp `Turn` với `move` chỉ nhận các nước đi trong tuple; cache theo tuple."""
    return create_model(
        "Turn",
        move=(Literal[moves], ...),  # type: ignore[valid-type]
        question=(str, ...),
    )
