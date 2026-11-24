"""Nước đi theo phần và schema JSON của lượt (một lớp `Turn` mỗi tuple)."""
from functools import cache
from typing import Annotated, Any, Literal, get_args

from pydantic import BaseModel, BeforeValidator, ConfigDict, create_model

from app.contracts import FollowUpKind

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
FOLLOW_UP_KINDS: tuple[str, ...] = get_args(FollowUpKind)
KIND_MOVES = ("dig", "clarify")  # the only moves whose kind is kept
KIND_VERSIONS = ("v8", "v9", "v10")  # versions whose Q&A turn carries a kind
FOCUS_VERSIONS = ("v8", "v9")  # versions whose Q&A turn also carries a focus (v10 drops it: output latency)
FOCUS_MAX_CHARS = 120


def moves_for(version: str, phase: str) -> tuple[str, ...]:
    """Nước đi hợp lệ của (phiên bản, phần)."""
    if phase not in _V6_EXTRA:
        raise ValueError(f"unknown phase: {phase!r}")
    base = QA_MOVES if phase == "qa" else CODE_MOVES
    if version == "v5":
        return base
    if version in ("v6", "v7", "v8", "v9", "v10"):
        return base + _V6_EXTRA[phase]
    raise ValueError(f"unknown interview prompt version: {version!r}")


def has_kinds(version: str, phase: str) -> bool:
    """The Q&A turn of this version carries a follow-up kind."""
    return version in KIND_VERSIONS and phase == "qa"


def has_focus(version: str, phase: str) -> bool:
    """The Q&A turn of this version carries a focus (the detail the follow-up asks about) before the kind."""
    return version in FOCUS_VERSIONS and phase == "qa"


def _known_kind(value: Any) -> Any:
    """An unknown kind (or none) is no kind, never a validation error: the fallback model may omit it.
    Spellings of a known code (" Own role", "how-it-works") are normalised first."""
    if not isinstance(value, str):
        return None
    code = value.strip().lower().replace("-", "_").replace(" ", "_")
    return code if code in FOLLOW_UP_KINDS else None


def _short_focus(value: Any) -> str | None:
    """The detail the model will ask about, trimmed; anything else (empty, not a string) is no focus."""
    if not isinstance(value, str):
        return None
    return " ".join(value.split())[:FOCUS_MAX_CHARS].strip() or None


def _kind_required(schema: dict[str, Any]) -> None:
    """List every property in ``required`` (focus and kind too): grammar-constrained providers stop at the last
    required key. The pydantic defaults stay None, so a reply without them still validates."""
    schema["required"] = list(schema["properties"])


def turn_model(moves: tuple[str, ...], kinds: bool = False, focus: bool = True) -> type[BaseModel]:
    """Lớp `Turn` với `move` chỉ nhận các nước đi trong tuple; `kinds`: thêm `kind` và (khi `focus`) `focus` (v8, v9);
    `focus=False` với `kinds`: chỉ `kind` (v10). Cache theo tham số đã chuẩn hóa (focus chỉ có nghĩa khi có kinds)."""
    return _turn_model(tuple(moves), kinds, kinds and focus)


@cache
def _turn_model(moves: tuple[str, ...], kinds: bool, focus: bool) -> type[BaseModel]:
    fields: dict[str, Any] = {"move": (Literal[moves], ...)}  # type: ignore[valid-type]
    if not kinds:
        return create_model("Turn", **fields, question=(str, ...))
    # focus (v8, v9) and kind before question: chosen first, so they steer the question instead of labelling it
    if focus:
        fields["focus"] = (Annotated[str | None, BeforeValidator(_short_focus)], None)
    fields["kind"] = (Annotated[FollowUpKind | None, BeforeValidator(_known_kind)], None)
    return create_model("Turn", __config__=ConfigDict(json_schema_extra=_kind_required), **fields,
                        question=(str, ...))
