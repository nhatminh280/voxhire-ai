"""Freeze a session's structure at start (SOW-01 §4, D2, task 2.7).

Design time: phases reference bank items as ``id@version``. Approve checks
every reference resolves. Start (the candidate's first join): the resolved
content is frozen into ``session.snapshot``; evaluation and the AI read the
snapshot, never the bank, so later bank edits cannot shift a session.
"""

from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.common.enums import SessionMode, SessionType
from app.models.interview import Interview
from app.models.session import InterviewSession
from app.services import bank_service, case_sources, tts_cache


def followups_enabled(session: InterviewSession) -> bool:
    """SOW-13 P5: whether the Orchestrator may ask one LLM follow-up per question.

    Only an AI-led screening asks any; there it is on unless HR switched
    ``structure.followups`` off (a structure without the key counts as on).
    The snapshot carries the resolved value, so the Orchestrator never guesses.
    """
    if session.type != SessionType.SCREENING or session.mode != SessionMode.AI_LED:
        return False
    return (session.structure or {}).get("followups") is not False


def _refs_of(phase: dict) -> list[tuple[str, str, str]]:
    """(ref key, bank kind, ref) for every bank reference of a phase."""
    out = []
    for key, value in (phase.get("refs") or {}).items():
        kind = bank_service.REF_KINDS.get(key)
        if kind is None:
            continue  # a plain setting (e.g. "assistant": false), not a bank ref
        for ref in value if isinstance(value, list) else [value]:
            out.append((key, kind, ref))
    return out


async def missing_refs(db: AsyncSession, interview: Interview) -> list[str]:
    """References of the active session's structure that do not resolve."""
    structure = interview.active_session.structure or {}
    missing = []
    for phase in structure.get("phases") or []:
        for _key, kind, ref in _refs_of(phase):
            if await bank_service.resolve_ref(db, kind, ref) is None:
                missing.append(f"{phase.get('id')}: {ref}")
    return missing


async def build_snapshot(db: AsyncSession, interview: Interview) -> dict:
    target = interview.active_session
    taken_at = datetime.now(UTC).isoformat()
    if not target.structure:
        # The single-session flow (no structure yet): freeze the case design.
        return {
            "version": 1, "legacy": True, "taken_at": taken_at,
            "plan": interview.plan, "assignment": interview.assignment,
        }
    phases = []
    for phase in target.structure.get("phases") or []:
        # Content from the case itself (task 3.17a), then bank refs.
        resolved: dict = case_sources.resolve(interview, phase)
        for key, kind, ref in _refs_of(phase):
            item = await bank_service.resolve_ref(db, kind, ref)
            if isinstance((phase.get("refs") or {}).get(key), list):
                resolved.setdefault(key, []).append(item)
            else:
                resolved[key] = item
        qset = resolved.get("question_set")
        if isinstance(qset, dict) and phase.get("kind") in tts_cache.VOICE_KINDS:
            # Each question's pre-synthesised audio, when it was made (task 3.14).
            resolved["question_set"] = {**qset, "questions": [
                {**q, "audio_key": tts_cache.audio_key_for(target.audio, q.get("text") or "")}
                for q in qset.get("questions") or []
            ]}
        phases.append({**phase, "resolved": resolved})
    return {
        "version": 1, "legacy": False, "taken_at": taken_at,
        "type": target.type, "mode": target.mode,
        "phases": phases, "context_refs": target.structure.get("context_refs"),
        "followups": followups_enabled(target),  # SOW-13 P5, read by the Orchestrator FSM
    }


async def ensure_snapshot(db: AsyncSession, interview: Interview) -> None:
    """Take the active session's snapshot once (idempotent; caller commits)."""
    target = interview.active_session
    if target.snapshot is None:
        target.snapshot = await build_snapshot(db, interview)
