"""HR routes of the AI candidate ranking (#89, recommend.py): the stored suggestion of a position, a recompute HR asks
for, HR's criteria, the full ranking and the A/B compare. Tables: activity_log (r: runs and criteria; w: criteria,
compares, runs through the job). Never changes a decision.

  GET  /api/recommendations?position=&k=   200 {position, items: [{case_id, score, reasons, flags, missing_must_have}],
                                                computed_at, pending}  (best first; the frontend seam
                                                src/hr/recommend.js). 404 / 503 when nothing usable is stored: the
                                                panel then keeps its score-based list.
  POST /api/recommendations/refresh {position}   202 {pending: true}: rank again now (503 ai_off)
  GET  /api/recommendations/criteria?position=   200 {position, criteria, defaults, is_default, updated_at, updated_by}
  PUT  /api/recommendations/criteria {position, criteria}   200 the same + pending: saved, ranked again in the background
  GET  /api/recommendations/ranking?position=    200 {position, items: [every field of the AI entry + rank], meta,
                                                criteria, criteria_changed, computed_at, pending}; 404 / 503 as GET
  POST /api/recommendations/compare {position, case_a, case_b}   200 {winner: A|B|tie, components, reasons, confidence,
                                                flags, missing_must_have, stored}; 404 case not in the position's
                                                batch, 422 same case, 503 ai_off / ranking_unavailable
"""
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, field_validator, model_validator

from .. import recommend
from ..db import get_db
from ..entities import User
from ..security import Actor, require_hr

router = APIRouter(prefix="/api", tags=["recommendations"], dependencies=[Depends(require_hr)])


_D = recommend.DEFAULTS


def _actor(a, db) -> str:
    u = db.get(User, a.sub) if isinstance(a, Actor) else None
    return u.email if u else "hr"


def _answer(fn, *args):
    try:
        return fn(*args)
    except recommend.NoAnswer as e:
        raise HTTPException(e.status, e.detail) from None


@router.get("/recommendations")
def get_recommendations(position: str = Query("", max_length=255), k: int = Query(5, ge=1, le=50),
                        db=Depends(get_db)):
    return _answer(recommend.answer, db, recommend.position_key(position), k)


class RefreshIn(BaseModel):
    position: str = Field("", max_length=255)


@router.post("/recommendations/refresh", status_code=202)
def refresh(body: RefreshIn, a: Actor = Depends(require_hr), db=Depends(get_db)):
    if not recommend.ai_on():
        raise HTTPException(503, "ai_off")
    recommend.request(recommend.position_key(body.position), actor=_actor(a, db), force=True)
    return {"pending": True}


class Weights(BaseModel):
    interview: float = Field(_D["weights"]["interview"], ge=0, le=1)
    oa: float = Field(_D["weights"]["oa"], ge=0, le=1)
    cv_fit: float = Field(_D["weights"]["cv_fit"], ge=0, le=1)

    @model_validator(mode="after")
    def _positive_sum(self):
        if self.interview + self.oa + self.cv_fit <= 0:
            raise ValueError("weights must have a positive sum")
        return self


class School(BaseModel):
    enabled: bool = False
    top_schools: list[str] = Field(default_factory=list, max_length=50)
    boost: float = Field(_D["school"]["boost"], ge=0, le=0.2)

    @field_validator("top_schools")
    @classmethod
    def _clean(cls, v: list[str]) -> list[str]:
        out: list[str] = []
        for s in v:
            s = " ".join(s.split())
            if len(s) > 200:
                raise ValueError("a school name is at most 200 characters")
            if s and s.casefold() not in {x.casefold() for x in out}:
                out.append(s)
        return out


class Custom(BaseModel):
    enabled: bool = False
    text: str = Field("", max_length=1000)
    boost: float = Field(_D["custom"]["boost"], ge=0, le=0.2)


class Criteria(BaseModel):
    weights: Weights = Field(default_factory=Weights)
    school: School = Field(default_factory=School)
    custom: Custom = Field(default_factory=Custom)


class CriteriaIn(BaseModel):
    position: str = Field("", max_length=255)
    criteria: Criteria


@router.get("/recommendations/criteria")
def get_criteria(position: str = Query("", max_length=255), db=Depends(get_db)):
    return recommend.criteria_view(db, recommend.position_key(position))


@router.put("/recommendations/criteria")
def put_criteria(body: CriteriaIn, a: Actor = Depends(require_hr), db=Depends(get_db)):
    key = recommend.position_key(body.position)
    pending = recommend.save_criteria(db, key, body.criteria.model_dump(), _actor(a, db))
    return {**recommend.criteria_view(db, key), "pending": pending}


@router.get("/recommendations/ranking")
def get_ranking(position: str = Query("", max_length=255), db=Depends(get_db)):
    return _answer(recommend.ranking, db, recommend.position_key(position))


class CompareIn(BaseModel):
    position: str = Field("", max_length=255)
    case_a: str = Field(max_length=36)
    case_b: str = Field(max_length=36)


@router.post("/recommendations/compare")
def post_compare(body: CompareIn, a: Actor = Depends(require_hr), db=Depends(get_db)):
    return _answer(recommend.compare, db, recommend.position_key(body.position), body.case_a, body.case_b,
                   _actor(a, db))
