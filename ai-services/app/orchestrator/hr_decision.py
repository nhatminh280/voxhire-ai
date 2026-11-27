"""What HR may decide for a v2 session that waits for HR, and the ``hr_decision`` field of its view (spec 4.2, 5.1)."""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType

from app.contracts import EndReason, InterviewContext, InterviewState as S

# The choices per reason (spec 5.1). ``no_show`` / ``precheck_failed``: the candidate saw nothing, so only a new date
# or cancel; ``candidate_left`` / ``worker_lost``: go on, score what exists, or cancel; the failures: score again or
# cancel. ``evaluation_failed`` is the Inspector's failure (wave 3).
HR_OPTIONS_V2: Mapping[str, tuple[str, ...]] = MappingProxyType({
    "no_show": ("reschedule", "cancel"),
    "precheck_failed": ("reschedule", "cancel"),
    "candidate_left": ("continue", "score_partial", "cancel"),
    "worker_lost": ("continue", "score_partial", "cancel"),
    "agent_failed": ("rescore", "cancel"),
    "evaluation_failed": ("rescore", "cancel"),
})


def hr_decision_of(ctx: InterviewContext) -> dict | None:
    """``{"reason", "since", "options"}`` while a v2 session waits for HR (``awaiting_hr``, ``failed``), else ``None``.

    ``since`` is ``None`` for a ``failed`` session that never got ``failed_at`` (it failed under wave 1).
    """
    if ctx.spec is None:
        return None
    if ctx.state == S.awaiting_hr:
        return {"reason": ctx.hr_reason, "since": ctx.awaiting_hr_since,
                "options": list(HR_OPTIONS_V2.get(ctx.hr_reason, ("cancel",)))}
    if ctx.state == S.failed:
        reason = (ctx.end_reason or EndReason.agent_failed).value
        return {"reason": reason, "since": ctx.failed_at,
                "options": list(HR_OPTIONS_V2.get(reason, ("rescore", "cancel")))}
    return None
