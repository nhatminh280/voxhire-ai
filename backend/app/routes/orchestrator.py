"""Webhooks from the Orchestrator v2 (contract 5.3): Phase 2 AI-led by voice.

  POST /api/orchestrator/webhook   X-Service-Key = BACKEND_WEBHOOK_KEY · X-Contract-Version: 2.0
  2xx = delivered (a duplicate seq too). 401/400 on a bad key / version (the Orchestrator dead-letters other 4xx).
"""
import hmac

from fastapi import APIRouter, Depends, Header, HTTPException, Request

from .. import config
from .. import orchestrator as orch
from ..db import get_db

router = APIRouter(prefix="/api/orchestrator", tags=["orchestrator"])


@router.post("/webhook")
async def webhook(request: Request, x_service_key: str = Header(default=""),
                  x_contract_version: str = Header(default=""), db=Depends(get_db)):
    if not config.BACKEND_WEBHOOK_KEY or not hmac.compare_digest(x_service_key, config.BACKEND_WEBHOOK_KEY):
        raise HTTPException(401, "bad_key")
    if x_contract_version != orch.CONTRACT_VERSION:
        raise HTTPException(400, "contract_version")
    try:
        env = await request.json()
    except ValueError:
        raise HTTPException(422, "bad_json")
    if not isinstance(env, dict) or not env.get("type"):
        raise HTTPException(422, "bad_envelope")
    from starlette.concurrency import run_in_threadpool
    result = await run_in_threadpool(orch.apply_webhook, db, env)
    return {"ok": True, "result": result}
