"""Translate the FSM trace into actions for the voice worker.

Pure: no I/O and no knowledge of the platform that runs the actions. Each trace element is
``{"event", "from", "to", "rejected", "effects"}`` as built by ``Runner.process``.
"""

from __future__ import annotations

END_STATES = frozenset(
    {"evaluating", "awaiting_review", "awaiting_hr", "completed", "failed", "canceled"})
FAILED_LINE = ("Xin lỗi, hệ thống đang gặp sự cố nên buổi phỏng vấn phải dừng tại đây. "
               "Cảm ơn bạn đã tham gia.")  # R18
_WORK_INTRO = "Bây giờ là phần làm bài: {items} bài trong {minutes} phút. Đề đã hiện trên màn hình."


def intro_line(phase: str, items: int, minutes: int) -> str | None:
    """Spoken intro of a part (Claude chọn). None: stay silent (quiz, unknown phase)."""
    if phase == "qa":
        return f"Phần hỏi đáp có {items} câu, trong khoảng {minutes} phút."
    if phase in ("coding", "project"):
        return _WORK_INTRO.format(items=items, minutes=minutes)
    return None


def actions_from_trace(trace: list[dict]) -> list[dict]:
    """Ordered worker actions: ``{"say": str}``, ``{"switch_mode": "code"}``, ``{"end": True}``."""
    out: list[dict] = []
    ended = False
    for step in trace:
        event, frm, to = step["event"], step["from"], step["to"]
        if event.get("type") == "agent_turn" and event.get("text"):
            out.append({"say": event["text"]})
        if to == "in_coding" and frm != "in_coding":  # also on rejoin: screen follows the part
            out.append({"switch_mode": "code"})
        for fx in step["effects"]:
            if fx.get("type") == "say":
                out.append({"say": fx["text"]})
            elif fx.get("type") == "part_intro":
                line = intro_line(fx["phase"], fx["items"], fx["minutes"])
                if line is not None:
                    out.append({"say": line})
        if to == "failed" and frm != "failed":
            out.append({"say": FAILED_LINE})
        if to in END_STATES and frm not in END_STATES:
            ended = True
    if ended:
        out.append({"end": True})  # at most one, always last
    return out
