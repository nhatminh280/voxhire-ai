"""Bank items: versioned edits and id@version resolution (SOW-01 §3.4, §4).

An edit pushes the current content into ``history`` and bumps ``version``,
so ``id@<any version>`` stays resolvable until a session snapshots it.
"""

import uuid
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.bank import Problem, QuestionSet, Rubric

KINDS: dict[str, type] = {
    "problems": Problem,
    "question-sets": QuestionSet,
    "rubrics": Rubric,
}
# Structure ref keys (SOW-01 §4) → bank kind.
REF_KINDS = {"problems": "problems", "question_set": "question-sets", "rubric": "rubrics"}


def content_of(item: Any) -> dict:
    return {f: getattr(item, f) for f in item.CONTENT}


def apply_edit(item: Any, new: dict) -> None:
    """Replace the content; keep the old one in history; bump the version."""
    item.history = [*item.history, {"version": item.version, **content_of(item)}]
    for field, value in new.items():
        setattr(item, field, value)
    item.version += 1


def parse_ref(ref: str) -> tuple[uuid.UUID, int | None]:
    """``"<uuid>@<version>"`` or a bare ``"<uuid>"`` (= latest). ValueError if malformed."""
    raw_id, _, raw_version = ref.partition("@")
    return uuid.UUID(raw_id), (int(raw_version) if raw_version else None)


async def resolve_ref(db: AsyncSession, kind: str, ref: str) -> dict | None:
    """The content ``ref`` points to, with its id and version; None when unknown."""
    try:
        item_id, version = parse_ref(ref)
    except ValueError:
        return None
    item = await db.get(KINDS[kind], item_id)
    if item is None:
        return None
    if version is None or version == item.version:
        return {"id": str(item.id), "version": item.version, **content_of(item)}
    for old in item.history:
        if old.get("version") == version:
            return {"id": str(item.id), **old}
    return None
