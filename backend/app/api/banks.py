"""Question / problem / rubric banks — HR CRUD (SOW-01 §3.4, task 2.8).

Items are shared across HR users. An edit keeps the previous version in
history (see bank_service); nothing is deleted, since scheduled sessions may
still reference an item.

List filters (SOW-13 oa): problems by ``kind`` (dsa | project | quiz) and
``language`` (``content.language``, "en" when absent); question sets by
``type`` and ``language``.
"""

import uuid
from collections.abc import Callable
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user
from app.databases.session import get_session
from app.models.bank import Problem
from app.models.user import User
from app.schemas.bank import (
    ProblemIn,
    ProblemOut,
    QuestionSetIn,
    QuestionSetOut,
    RubricIn,
    RubricOut,
)
from app.services import bank_service

router = APIRouter(prefix="/banks", tags=["banks"])


def _no_filters() -> dict:
    return {}


def _problem_filters(
    kind: Literal["dsa", "project", "quiz"] | None = Query(None),
    language: str | None = Query(None, max_length=8, description="content.language (default en)"),
) -> dict:
    return {"kind": kind, "language": language}


def _question_set_filters(
    type_: Literal["qa", "behavioral", "oa"] | None = Query(None, alias="type"),
    language: str | None = Query(None, max_length=8),
) -> dict:
    return {"type": type_, "language": language}


def _language_of(item) -> str:
    """A question set's language column, or a problem's ``content.language``."""
    if isinstance(item, Problem):
        return (item.content or {}).get("language") or "en"
    return item.language


def _mount(
    kind: str,
    schema_in: type[BaseModel],
    schema_out: type[BaseModel],
    filters: Callable[..., dict] = _no_filters,
) -> None:
    model = bank_service.KINDS[kind]

    async def _get(db: AsyncSession, item_id: uuid.UUID):
        item = await db.get(model, item_id)
        if item is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, f"{kind} item not found")
        return item

    @router.get(f"/{kind}", response_model=list[schema_out], name=f"list_{kind}")
    async def list_items(
        where: Annotated[dict, Depends(filters)],
        status_: str | None = Query(None, alias="status"),
        db: AsyncSession = Depends(get_session),
        user: User = Depends(get_current_user),
    ):
        # The bank is shared by every HR user, but a draft is its author's:
        # a phase's own question set may hold a candidate's context (P11).
        stmt = (
            select(model)
            .where(or_(model.status != "draft", model.created_by == user.id))
            .order_by(model.updated_at.desc())
        )
        if status_:
            stmt = stmt.where(model.status == status_)
        for column in ("kind", "type"):
            if where.get(column):
                stmt = stmt.where(getattr(model, column) == where[column])
        items = list((await db.scalars(stmt)).all())
        if where.get("language"):  # a JSONB field on problems: filtered here, not in SQL
            items = [i for i in items if _language_of(i) == where["language"]]
        return items

    @router.get(f"/{kind}/{{item_id}}", response_model=schema_out, name=f"get_{kind}")
    async def get_item(
        item_id: uuid.UUID,
        db: AsyncSession = Depends(get_session),
        _user: User = Depends(get_current_user),
    ):
        return await _get(db, item_id)

    @router.post(f"/{kind}", response_model=schema_out, status_code=201, name=f"create_{kind}")
    async def create_item(
        body: schema_in,  # type: ignore[valid-type]
        db: AsyncSession = Depends(get_session),
        user: User = Depends(get_current_user),
    ):
        item = model(**body.model_dump(), version=1, status="draft", history=[], created_by=user.id)
        db.add(item)
        await db.commit()
        await db.refresh(item)
        return item

    @router.put(f"/{kind}/{{item_id}}", response_model=schema_out, name=f"update_{kind}")
    async def update_item(
        item_id: uuid.UUID,
        body: schema_in,  # type: ignore[valid-type]
        db: AsyncSession = Depends(get_session),
        _user: User = Depends(get_current_user),
    ):
        item = await _get(db, item_id)
        bank_service.apply_edit(item, body.model_dump())
        await db.commit()
        await db.refresh(item)
        return item

    @router.post(f"/{kind}/{{item_id}}/approve", response_model=schema_out, name=f"approve_{kind}")
    async def approve_item(
        item_id: uuid.UUID,
        db: AsyncSession = Depends(get_session),
        _user: User = Depends(get_current_user),
    ):
        item = await _get(db, item_id)
        item.status = "approved"
        await db.commit()
        await db.refresh(item)
        return item


_mount("problems", ProblemIn, ProblemOut, _problem_filters)
_mount("question-sets", QuestionSetIn, QuestionSetOut, _question_set_filters)
_mount("rubrics", RubricIn, RubricOut)
