from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.conversation_log import ConversationLog


async def _next_turn_index(session: AsyncSession, interview_id: UUID) -> int:
    result = await session.execute(
        select(func.count())
        .select_from(ConversationLog)
        .where(ConversationLog.interview_id == interview_id)
    )
    return int(result.scalar() or 0)


async def log_assistant_exchange(
    session: AsyncSession,
    interview_id: UUID,
    *,
    question: str,
    reply: str,
    ai_prompt: str | None,
    model: str | None,
    tokens_input: int,
    tokens_output: int,
    latency_ms: int | None,
) -> None:
    """Record one coding-assistant exchange as two turns (candidate + ai).

    The caller owns the transaction (does not commit here).
    """
    base = await _next_turn_index(session, interview_id)
    session.add(
        ConversationLog(
            interview_id=interview_id,
            turn_index=base,
            source="coding_assistant",
            role="candidate",
            content=question,
        )
    )
    session.add(
        ConversationLog(
            interview_id=interview_id,
            turn_index=base + 1,
            source="coding_assistant",
            role="ai",
            content=reply,
            ai_prompt=ai_prompt,
            model=model,
            tokens_input=tokens_input,
            tokens_output=tokens_output,
            latency_ms=latency_ms,
        )
    )
