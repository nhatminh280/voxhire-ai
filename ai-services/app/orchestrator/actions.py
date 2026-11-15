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


def _ui(type_: str, payload: dict) -> dict:
    return {"ui": {"type": type_, "payload": payload}}


def actions_from_trace(trace: list[dict], problem: dict | None = None) -> list[dict]:
    """Ordered worker actions: ``{"say": str}``, ``{"switch_mode": "code"}``, ``{"ui": {...}}``,
    ``{"end": True}``; the session flow adds ``{"play": {...}}``, ``{"say_line": {...}}`` and
    ``{"save_answer": {...}}``.

    ``problem`` = ``{"index", "total", "deadline"}`` of the item now open (None outside coding or
    while no item is open): a step with a ``problem_start`` request, or a step that enters coding
    (a rejoin mid-item re-asks with a ``say``, M2), puts one ``ui:problem`` right after the screen
    switch, before any line of that step, so the item is on screen before the agent talks about it.
    """
    out: list[dict] = []
    ended = False
    for step in trace:
        event, frm, to = step["event"], step["from"], step["to"]
        if event.get("type") == "agent_turn" and event.get("text"):
            out.append({"say": event["text"]})
        entered = to == "in_coding" and frm != "in_coding"
        if entered:  # also on rejoin: screen follows the part
            out.append({"switch_mode": "code"})
        starts = any(fx.get("type") == "request_agent_turn" and fx.get("trigger") == "problem_start"
                     for fx in step["effects"])
        if problem is not None and (starts or entered):
            out.append(_ui("ui:problem", problem))  # the screen first: the intro says it is shown
        for fx in step["effects"]:
            if fx.get("type") == "say":
                out.append({"say": fx["text"]})
            elif fx.get("type") == "part_intro":
                line = intro_line(fx["phase"], fx["items"], fx["minutes"])
                if line is not None:
                    out.append({"say": line})
            elif fx.get("type") == "timer_warning":
                out.append(_ui("ui:timer_warning", {"phase": fx.get("phase")}))
            # SOW-11 session flow (task 3.6): scripted lines by id, answers, phases, pause.
            elif fx.get("type") == "play_question":
                out.append({"play": {k: fx[k] for k in ("question_id", "text", "audio_key")}})
            elif fx.get("type") == "say_line":
                out.append({"say_line": {k: fx.get(k) for k in ("line_id", "text", "audio_key")}})
            elif fx.get("type") == "show_text":
                out.append(_ui("ui:show_text", {"text": fx["text"]}))
            elif fx.get("type") == "phase_started":
                out.append(_ui("ui:phase", {k: fx.get(k) for k in ("phase_id", "kind", "deadline",
                                                                     "problem_refs")}))
            elif fx.get("type") == "save_answer":
                out.append({"save_answer": {k: v for k, v in fx.items() if k != "type"}})
            elif fx.get("type") == "notify_hr" and fx.get("kind") == "paused":
                out.append(_ui("ui:paused", {"reason": fx.get("message")}))
            elif fx.get("type") == "notify_hr" and fx.get("kind") == "resumed":
                out.append(_ui("ui:resumed", {}))
        if to == "failed" and frm != "failed":
            out.append({"say": FAILED_LINE})
        if to in END_STATES and frm not in END_STATES:
            ended = True
    if ended:
        out.append({"end": True})  # at most one, always last
    return out
