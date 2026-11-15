"""Question / problem / rubric banks — HR CRUD (SOW-01 §3.4, task 2.8).

Items are shared across HR users. An edit keeps the previous version in
history (see bank_service); nothing is deleted, since scheduled sessions may
still reference an item.
"""

import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user
from app.databases.session import get_session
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


def _mount(kind: str, schema_in: type[BaseModel], schema_out: type[BaseModel]) -> None:
    model = bank_service.KINDS[kind]

    async def _get(db: AsyncSession, item_id: uuid.UUID):
        item = await db.get(model, item_id)
        if item is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, f"{kind} item not found")
        return item

    @router.get(f"/{kind}", response_model=list[schema_out], name=f"list_{kind}")
    async def list_items(
        status_: str | None = Query(None, alias="status"),
        db: AsyncSession = Depends(get_session),
        _user: User = Depends(get_current_user),
    ):
        stmt = select(model).order_by(model.updated_at.desc())
        if status_:
            stmt = stmt.where(model.status == status_)
        return list((await db.scalars(stmt)).all())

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


_mount("problems", ProblemIn, ProblemOut)
_mount("question-sets", QuestionSetIn, QuestionSetOut)
_mount("rubrics", RubricIn, RubricOut)
