"""Interviewer link token + guard (SOW-13 P2): one token opens ONE session."""

import uuid

import httpx
import pytest
from fastapi import FastAPI
from jose import JWTError

from app.api.deps import (
    INTERVIEWER_OR_STAFF,
    PARTICIPANT_OR_STAFF,
    STAFF_ONLY,
    Principal,
)
from app.databases.session import get_session
from app.services.auth_service import (
    create_candidate_token,
    create_interviewer_token,
    decode_candidate_token,
    decode_interviewer_token,
)


def test_the_token_names_its_session_and_is_not_a_candidate_token():
    sid = uuid.uuid4()
    token = create_interviewer_token(sid, None)
    assert decode_interviewer_token(token) == str(sid)
    with pytest.raises(JWTError):
        decode_candidate_token(token)
    with pytest.raises(JWTError):
        decode_interviewer_token(create_candidate_token(sid, None))


def _app() -> FastAPI:
    app = FastAPI()

    async def _no_db():
        yield None

    app.dependency_overrides[get_session] = _no_db

    @app.get("/iv/{interview_id}")
    async def iv(p: Principal = INTERVIEWER_OR_STAFF):
        return {"kind": p.kind}

    @app.get("/any/{interview_id}")
    async def anyone(p: Principal = PARTICIPANT_OR_STAFF):
        return {"kind": p.kind}

    @app.get("/staff/{interview_id}")
    async def staff(p: Principal = STAFF_ONLY):
        return {"kind": p.kind}

    return app


async def _get(path: str, token: str, *, header: bool = True) -> httpx.Response:
    transport = httpx.ASGITransport(app=_app())
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
        if header:
            return await c.get(path, headers={"X-Interviewer-Token": token})
        return await c.get(path, params={"it": token})


async def test_the_link_opens_its_own_session_by_header_or_query():
    sid = uuid.uuid4()
    token = create_interviewer_token(sid, None)
    assert (await _get(f"/iv/{sid}", token)).json() == {"kind": "interviewer"}
    assert (await _get(f"/any/{sid}", token, header=False)).json() == {"kind": "interviewer"}


async def test_the_link_does_not_open_another_session_or_a_staff_route():
    sid = uuid.uuid4()
    token = create_interviewer_token(sid, None)
    assert (await _get(f"/iv/{uuid.uuid4()}", token)).status_code == 403
    assert (await _get(f"/staff/{sid}", token)).status_code == 403
    assert (await _get(f"/iv/{sid}", "not-a-token")).status_code == 401
