"""HR routes of the AI candidate ranking (#89 phase 1, recommend.py): the stored suggestion of a position, and a
recompute HR asks for. Tables: activity_log (r: the stored runs; w through the job). Never changes a decision.

  GET  /api/recommendations?position=&k=   200 {position, items: [{case_id, score, reasons, flags, missing_must_have}],
                                                computed_at, pending}  (best first; the frontend seam
                                                src/hr/recommend.js). 404 / 503 when nothing usable is stored: the
                                                panel then keeps its score-based list.
  POST /api/recommendations/refresh {position}   202 {pending: true}: rank again now (503 ai_off)
"""
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from .. import recommend
from ..db import get_db
from ..entities import User
from ..security import Actor, require_hr

router = APIRouter(prefix="/api", tags=["recommendations"], dependencies=[Depends(require_hr)])


@router.get("/recommendations")
def get_recommendations(position: str = Query("", max_length=255), k: int = Query(5, ge=1, le=50),
                        db=Depends(get_db)):
    try:
        return recommend.answer(db, recommend.position_key(position), k)
    except recommend.NoAnswer as e:
        raise HTTPException(e.status, e.detail) from None


class RefreshIn(BaseModel):
    position: str = Field("", max_length=255)


@router.post("/recommendations/refresh", status_code=202)
def refresh(body: RefreshIn, a: Actor = Depends(require_hr), db=Depends(get_db)):
    if not recommend.ai_on():
        raise HTTPException(503, "ai_off")
    u = db.get(User, a.sub) if isinstance(a, Actor) else None
    recommend.request(recommend.position_key(body.position), actor=u.email if u else "hr", force=True)
    return {"pending": True}
