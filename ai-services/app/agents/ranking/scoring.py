"""Scoring and ordering of a batch, pure code (no model, no clock, no randomness).

``score = Σ w·c / Σ w`` over the components a candidate has (``interview``, ``oa``, ``cv_fit``, each in 0-1), plus the
school and custom boosts. A missing component never counts as zero: its weight is shared among the others. The batch is
ordered on the unrounded score; ties break on ``candidate_id``, never on the order of the request.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from app.agents.ranking.models import Weights

NEAR_TIE = 0.03  # unrounded score gap under which two candidates are "close"
HIGH_GAP = 0.10
MEDIUM_GAP = 0.05
COMPONENTS = ("interview", "oa", "cv_fit")


@dataclass
class Scored:
    """One candidate after the model steps: components in 0-1 (``None`` = missing) and the boosts that applied."""

    candidate_id: str
    interview: float | None = None
    oa: float | None = None
    cv_fit: float | None = None
    stage: int | None = None
    school_boost: float = 0.0
    custom_boost: float = 0.0
    flags: list[str] = field(default_factory=list)
    raw: float = 0.0
    tier: int = 0  # 0 = compared on the final stage; higher = an earlier stage, then no interview score


def normalised_weights(w: Weights) -> dict[str, float]:
    """The weights as fractions of their sum (the sum is positive: the model validates it)."""
    total = w.interview + w.oa + w.cv_fit
    return {"interview": w.interview / total, "oa": w.oa / total, "cv_fit": w.cv_fit / total}


def base_score(s: Scored, weights: dict[str, float]) -> float:
    """Weighted mean of the components ``s`` has. All present weights zero: equal weights over what is present."""
    present = {k: getattr(s, k) for k in COMPONENTS if getattr(s, k) is not None}
    if not present:
        return 0.0
    total = sum(weights[k] for k in present)
    if total <= 0:
        return sum(present.values()) / len(present)
    return sum(weights[k] * v for k, v in present.items()) / total


def final_stage(items: list[Scored]) -> int | None:
    """The highest stage among candidates that have an interview score; ``None`` when there is none."""
    stages = [s.stage for s in items if s.interview is not None and s.stage is not None]
    return max(stages) if stages else None


MISSING_TIER = 9  # no interview score: after every candidate who has one


def assign_tiers(items: list[Scored], final: int | None = None) -> bool:
    """The round is the first sort key, like the HR overview's own ranking: tier 0 = compared on the final stage, tier
    ``final - stage`` for a candidate who stopped earlier (flag ``not_final_stage``), ``MISSING_TIER`` for one with no
    interview score (flag ``interview_missing``) whenever somebody has one.

    ``final`` is the batch's final stage when the caller knows it (a comparison of two candidates); else it is the
    highest stage among ``items``. Returns True when known stages differ.
    """
    anyone_interviewed = any(s.interview is not None for s in items)
    seen = final_stage(items)
    top = seen if final is None else (final if seen is None else max(final, seen))  # a stage above `final` is still final
    mixed = len({s.stage for s in items if s.interview is not None and s.stage is not None}) > 1
    for s in items:
        s.tier = 0
        if s.interview is None:
            if "interview_missing" not in s.flags:
                s.flags.append("interview_missing")
            if anyone_interviewed:
                s.tier = MISSING_TIER
        elif top is not None and s.stage is not None and s.stage < top:
            s.tier = top - s.stage
            s.flags.append("not_final_stage")
        elif top is not None and s.stage is None and seen is not None:
            s.tier = 1  # its round is not stated while others state theirs: it cannot be shown to be final
            s.flags.append("not_final_stage")
    return mixed


def score_all(items: list[Scored], weights: dict[str, float]) -> None:
    for s in items:
        s.raw = base_score(s, weights) + s.school_boost + s.custom_boost


def order(items: list[Scored]) -> list[Scored]:
    """Tier first, then the unrounded score (high first), then ``candidate_id``."""
    return sorted(items, key=lambda s: (s.tier, -round(s.raw, 9), s.candidate_id))  # equal up to float noise = equal


def near_ties(ordered: list[Scored]) -> dict[str, list[str]]:
    """For each candidate, the ids in the same tier whose unrounded score is within ``NEAR_TIE``."""
    out: dict[str, list[str]] = {}
    for s in ordered:
        out[s.candidate_id] = sorted(
            o.candidate_id for o in ordered
            if o is not s and o.tier == s.tier and abs(o.raw - s.raw) < NEAR_TIE
        )
    return out


def to_100(raw: float) -> int:
    """0-100, halves rounded up (``round`` would send 62.5 to 62 and 63.5 to 64)."""
    return math.floor(100 * min(max(raw, 0.0), 1.0) + 0.5 + 1e-9)


def confidence(gap: float) -> str:
    return "high" if gap >= HIGH_GAP else "medium" if gap >= MEDIUM_GAP else "low"
