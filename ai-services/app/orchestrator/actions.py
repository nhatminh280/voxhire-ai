"""Translate the FSM trace into actions for the voice worker.

Pure: no I/O and no knowledge of the platform that runs the actions. Each trace element is
``{"event", "from", "to", "rejected", "effects"}`` as built by ``Runner.process``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from app.contracts import SessionMode, SessionType

if TYPE_CHECKING:
    from app.contracts import SessionCreate

END_STATES = frozenset(
    {"evaluating", "awaiting_review", "awaiting_hr", "completed", "failed", "canceled"})
FAILED_LINE = ("Xin lỗi, hệ thống đang gặp sự cố nên buổi phỏng vấn phải dừng tại đây. "
               "Cảm ơn bạn đã tham gia.")  # R18
FAILED_LINE_EN = ("Sorry, the system has run into a problem, so the interview has to stop here. "
                  "Thank you for taking part.")
_WORK_INTRO = "Bây giờ là phần làm bài: {items} bài trong {minutes} phút. Đề đã hiện trên màn hình."
_QA_INTRO_EN = "The questions part has {items} question{s} and takes about {minutes} minute{ms}."
_WORK_INTRO_EN = "Now the coding part: {items} problem{s} in {minutes} minute{ms}. The problem statement is on your screen."


def _en(template: str, items: int, minutes: int) -> str:
    """An English intro with the plurals right ("1 question", "2 questions")."""
    return template.format(items=items, minutes=minutes, s="" if items == 1 else "s", ms="" if minutes == 1 else "s")


def failed_line(language: str = "vi") -> str:
    """The failure line in the session language (R2): ``en`` is English, anything else Vietnamese, as before."""
    return FAILED_LINE_EN if language == "en" else FAILED_LINE


def intro_line(phase: str, items: int, minutes: int, language: str = "vi") -> str | None:
    """Spoken intro of a part (Claude chọn), in the session language (R2). None: stay silent (quiz, unknown phase)."""
    if phase == "qa":
        if language == "en":
            return _en(_QA_INTRO_EN, items, minutes)
        return f"Phần hỏi đáp có {items} câu, trong khoảng {minutes} phút."
    if phase in ("coding", "project"):
        if language == "en":
            return _en(_WORK_INTRO_EN, items, minutes)
        return _WORK_INTRO.format(items=items, minutes=minutes)
    return None


def _ui(type_: str, payload: dict) -> dict:
    return {"ui": {"type": type_, "payload": payload}}


def actions_from_trace(trace: list[dict], problem: dict | None = None, language: str = "vi") -> list[dict]:
    """Ordered worker actions: ``{"say": str}``, ``{"switch_mode": "code"}``, ``{"ui": {...}}``,
    ``{"end": True}``.

    ``language`` is the session's (``vi`` | ``en``): the part intros and the failure line are said in it (R2).

    ``problem`` = ``{"index", "total", "deadline"}`` of the item now open (None outside coding or
    while no item is open): a step with a ``problem_start`` request, or a step that enters coding
    (a rejoin mid-item re-asks with a ``say``, M2), puts one ``ui:problem`` right after the screen
    switch, before any line of that step, so the item is on screen before the agent talks about it.
    """
    out: list[dict] = []
    ended = False
    for step in trace:
        event, frm, to = step["event"], step["from"], step["to"]
        # a refused job result (v2, e.g. "stale job") never reached the transcript: it is not said
        if event.get("type") == "agent_turn" and event.get("text") and not (step["rejected"] and event.get("job_id")):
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
                line = intro_line(fx["phase"], fx["items"], fx["minutes"], language)
                if line is not None:
                    out.append({"say": line})
            elif fx.get("type") == "timer_warning":
                out.append(_ui("ui:timer_warning", {"phase": fx.get("phase")}))
        if to == "failed" and frm != "failed":
            out.append({"say": failed_line(language)})
        if to in END_STATES and frm not in END_STATES:
            ended = True
    if ended:
        out.append({"end": True})  # at most one, always last
    return out


def v2_actions(spec: SessionCreate | None, actions: list[dict]) -> list[dict]:
    """Actions a v2 session lets through (spec 3.1); a v1 session (``spec`` None) is left as is.

    The worker has no screen commands in v2, and only a ``screening``/``ai`` session has the AI speak
    (so the failure line goes too elsewhere). ``end`` always stays, last.
    """
    if spec is None:
        return actions
    speaks = spec.session_type == SessionType.screening and spec.mode == SessionMode.ai
    out = [a for a in actions
           if "end" not in a and "switch_mode" not in a and "ui" not in a and ("say" not in a or speaks)]
    return out + [a for a in actions if "end" in a][:1]
