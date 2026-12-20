"""Rank a batch and compare two candidates: the model reads (``reading``), the code scores (``scoring``).

``client`` is anything with ``call(agent, messages, result_type, *, interview_id)`` (``LlmClient``). Nothing is stored and
nothing outside the answer changes. A failed model step drops that component for that candidate (never a zero); when
more than ``MAX_FAILED_SHARE`` of the batch lost the CV fit the batch is not ranked (``RankingUnavailable``).
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any

from app.agents.planning.cv_analysis import quote_in_cv
from app.agents.ranking import jd_skills, reading, refine
from app.agents.ranking.explain import compare_reasons, explain_candidate
from app.agents.ranking.models import (
    CandidateIn,
    CompareComponents,
    CompareRequest,
    CompareResponse,
    Components,
    Criteria,
    CvFit,
    Jd,
    RankedCandidate,
    RankMeta,
    RankRequest,
    RankResponse,
    SkillEvidence,
)
from app.agents.ranking.scoring import (
    NEAR_TIE,
    Scored,
    assign_tiers,
    confidence,
    near_ties,
    normalised_weights,
    order,
    score_all,
    to_100,
)

logger = logging.getLogger(__name__)

MAX_FAILED_SHARE = 0.30
WORKERS = 16  # model calls wait on the network, so a batch of up to 16 candidates is read all at once


class RankingUnavailable(Exception):
    """Too many model steps failed to rank the batch (the route answers 503)."""


@dataclass
class _Work:
    cand: CandidateIn
    scored: Scored
    masked: str = ""
    skills: list[SkillEvidence] = field(default_factory=list)
    fit_error: bool = False
    compared: tuple[float, int] | None = None  # head-to-head comparisons won / made (top group only)


def _read_all(
    jd_source: Callable[[], Jd], criteria: Criteria, cands: list[CandidateIn], client: Any, *, run_id: str, workers: int
) -> tuple[list[_Work], int]:
    """The model steps for every candidate. Returns the work items and how many CV-fit steps failed on an error.

    Each candidate is one chain (find the school, mask it, then the CV fit and the skill reading side by side) and the chains
    run side by side, so a candidate never waits for the others to finish a step: the time of a batch is about the time of
    its slowest chain. ``jd_source`` returns the JD with its must-haves; the school reads do not need it and start at once,
    while the JD is being read.
    """
    cands = [c.model_copy(update={"cv_text": reading.clean_cv(c.cv_text)}) for c in cands]
    works = [_Work(c, Scored(candidate_id=c.candidate_id, stage=c.interview.stage)) for c in cands]
    wants_school = criteria.school.enabled

    for w in works:
        if w.cand.stored is not None:  # read by an earlier ranking: no model call
            st = w.cand.stored
            w.scored.cv_fit = None if st.cv_fit is None else st.cv_fit / 100
            # a stored boost counts only while its switch is on now (the criteria may have changed since the ranking)
            w.scored.school_boost = st.school_boost if criteria.school.enabled else 0.0
            w.scored.custom_boost = st.custom_boost if criteria.custom.enabled else 0.0
            w.skills = [SkillEvidence(skill=k.skill, status=k.status, quote=k.quote) for k in st.skills]

    def mask(w: _Work, sch: reading.SchoolRead | None) -> None:
        cv = w.cand.cv_text
        if sch is not None:
            names = [sch.school, sch.quote]
            w.masked, hits = reading.mask_school(cv, names, keyword_fallback=False)
            if hits == 0:  # the school never matched a single line: do not trust the position
                w.masked, _ = reading.mask_school(cv, names, keyword_fallback=True)
            if sch.aliases:  # acronyms and other names of the school, on every line they appear
                w.masked, _ = reading.mask_school(w.masked, sch.aliases, keyword_fallback=False)
            if wants_school and sch.matched:
                w.scored.school_boost = criteria.school.boost
        else:
            w.masked, _ = reading.mask_school(cv, [], keyword_fallback=True)
            if wants_school:
                w.scored.flags.append("school_not_found")

    def chain(w: _Work) -> None:
        """One candidate from the CV to its readings; only this thread touches ``w`` until it returns."""
        if w.cand.stored is not None:
            return
        cid = w.cand.candidate_id
        if not w.cand.cv_text.strip():  # nothing to read, but the school flag is raised as before
            mask(w, None)
            return
        sch, _err = reading.read_school(client, w.cand, criteria, interview_id=f"{run_id}-s-{cid}")
        mask(w, sch)
        jd = jd_source()
        fit_f = inner.submit(reading.read_fit, client, jd, w.masked, interview_id=f"{run_id}-f-{cid}")
        ext_f = (inner.submit(reading.read_extract, client, jd, criteria, w.masked, interview_id=f"{run_id}-x-{cid}")
                 if reading.wants_extract(jd, criteria) else None)
        fit, _ = fit_f.result()
        if fit is None:
            w.fit_error = True
        else:
            w.scored.cv_fit = fit.fit / 100
        if ext_f is not None:
            ext, _ = ext_f.result()
            if ext is None:
                w.scored.flags.append("evidence_missing")  # the skill/criterion reading failed: no skill rows, no custom boost
            else:
                w.skills = reading.verified_skills(jd, ext, w.masked)
                if (criteria.custom.enabled and ext.custom_evidenced
                        and quote_in_cv(ext.custom_quote, reading.for_quotes(w.masked))):
                    w.scored.custom_boost = criteria.custom.boost

    with ThreadPoolExecutor(max_workers=max(1, workers)) as inner, \
            ThreadPoolExecutor(max_workers=max(1, min(workers, len(works)))) as outer:
        list(outer.map(chain, works))
    failed = sum(1 for w in works if w.fit_error)
    for w in works:
        if w.scored.cv_fit is None:
            w.scored.flags.append("cv_fit_missing")
    return works, failed


def _read_with_jd(
    req_jd: Jd, criteria: Criteria, cands: list[CandidateIn], client: Any, *, run_id: str, workers: int
) -> tuple[Jd, str, bool, list[_Work], int]:
    """``_read_all`` while the JD's must-haves are read at the same time (when the caller sent none)."""
    with ThreadPoolExecutor(max_workers=1) as one:
        jd_future = one.submit(_resolve_jd, req_jd, client, run_id)
        works, failed = _read_all(lambda: jd_future.result()[0], criteria, cands, client, run_id=run_id, workers=workers)
        jd, source, unavailable = jd_future.result()
    return jd, source, unavailable, works, failed


def _fill_inputs(works: list[_Work]) -> None:
    for w in works:
        s, c = w.scored, w.cand
        s.interview = None if c.interview.score is None else c.interview.score / 100
        s.oa = None if c.oa.score is None else c.oa.score / 100
        if s.oa is None:
            s.flags.append("oa_missing")
        if s.interview is None:
            s.flags.append("interview_missing")


def _resolve_jd(jd: Jd, client: Any, run_id: str) -> tuple[Jd, str, bool]:
    """The JD with its must-haves: the caller's, else the ones read from the JD. Returns ``(jd, source, unavailable)``."""
    if jd.must_have:
        return jd, "request", False
    found = jd_skills.extract_must_have(client, jd.text, run_id=run_id)
    if found is None:
        return jd, "none", True
    return (jd.model_copy(update={"must_have": found}), "jd", False) if found else (jd, "none", False)


def _missing(must_have: list[str], w: "_Work") -> tuple[list[str], bool | None]:
    """The must-haves the CV does not show in real use, and whether it meets them all (``None`` when that cannot be said)."""
    s = w.scored
    if not must_have or s.cv_fit is None or "evidence_missing" in s.flags:
        return [], None
    shown = {k.skill.casefold() for k in w.skills if k.status == "evidenced"}
    missing = [m for m in must_have if m.casefold() not in shown]
    return missing, not missing


def _components(s: Scored) -> Components:
    r = lambda v: None if v is None else round(v, 3)  # noqa: E731
    return Components(
        interview=r(s.interview), oa=r(s.oa), cv_fit=r(s.cv_fit),
        school_boost=round(s.school_boost, 3), custom_boost=round(s.custom_boost, 3),
    )


def rank_candidates(
    req: RankRequest, client: Any, *, run_id: str = "rank", cost: Callable[[], float] | None = None, workers: int = WORKERS,
    do_refine: bool = False,
) -> RankResponse:
    weights = normalised_weights(req.criteria.weights)
    jd, mh_source, mh_unavailable, works, failed = _read_with_jd(req.jd, req.criteria, req.candidates, client, run_id=run_id,
                                                                 workers=workers)
    if failed / len(works) > MAX_FAILED_SHARE:
        logger.warning("rank: %d of %d CV reads failed", failed, len(works))
        raise RankingUnavailable
    if do_refine:  # head to head inside the top group, where a pointwise CV fit saturates
        top = refine.refine_top([(w.cand.candidate_id, w.scored.cv_fit, w.masked) for w in works
                                 if w.scored.cv_fit is not None and w.cand.stored is None],
                                jd, client, run_id=run_id, workers=workers)
        for w in works:
            if w.cand.candidate_id in top:
                w.scored.cv_fit, won, made = top[w.cand.candidate_id]
                w.compared = (won, made)
    _fill_inputs(works)
    items = [w.scored for w in works]
    mixed = assign_tiers(items)
    score_all(items, weights)
    ordered = order(items)
    ties = near_ties(ordered)
    by_id = {w.cand.candidate_id: w for w in works}
    graders = sorted({w.cand.interview.grader.prompt_version for w in works if w.cand.interview.grader and w.cand.interview.grader.prompt_version})
    warnings = ((["mixed_grader_versions"] if len(graders) > 1 else []) + (["mixed_stages"] if mixed else [])
                + (["must_have_unavailable"] if mh_unavailable else []))
    out: list[RankedCandidate] = []
    for i, s in enumerate(ordered, start=1):
        w = by_id[s.candidate_id]
        comp = _components(s)
        flags = list(dict.fromkeys(s.flags))
        missing, meets = _missing(jd.must_have, w)
        out.append(RankedCandidate(
            candidate_id=s.candidate_id, rank=i, score_100=to_100(s.raw), components=comp,
            cv_fit=CvFit(score=None if s.cv_fit is None else round(100 * s.cv_fit), skills=w.skills),
            explanation=explain_candidate(comp, w.skills, flags, lang=req.jd.language,
                                          boost_school=s.school_boost, boost_custom=s.custom_boost, compared=w.compared,
                                          missing=missing),
            flags=flags, near_tie_with=ties[s.candidate_id], missing_must_have=missing, meets_must_have=meets,
        ))
    meta = RankMeta(
        weights_used={k: round(v, 4) for k, v in weights.items()}, school_applied=req.criteria.school.enabled,
        grader_versions=graders, warnings=warnings, cost_usd=round(cost() if cost else 0.0, 5),
        must_have=jd.must_have, must_have_source=mh_source,
    )
    logger.info("rank: n=%d failed_fit=%d warnings=%s", len(works), failed, ",".join(warnings) or "-")
    return RankResponse(ranking=out, meta=meta)


def compare_candidates(
    req: CompareRequest, client: Any, *, run_id: str = "compare", workers: int = 4
) -> CompareResponse:
    """The same reading, tiers and score as the ranking, so a comparison never disagrees with it: a candidate compared on
    the final stage beats one who is not; within a tier the higher score wins (``tie`` under ``NEAR_TIE``)."""
    weights = normalised_weights(req.criteria.weights)
    jd, _source, _unavailable, works, failed = _read_with_jd(req.jd, req.criteria, [req.a, req.b], client, run_id=run_id,
                                                             workers=workers)
    if failed:
        raise RankingUnavailable
    _fill_inputs(works)
    items = [w.scored for w in works]
    assign_tiers(items, final=req.final_stage)
    score_all(items, weights)
    sa, sb = items
    gap = sa.raw - sb.raw
    if sa.tier != sb.tier:
        winner, shown_gap, conf = ("A" if sa.tier < sb.tier else "B"), abs(gap), "high"
    else:
        winner = "tie" if abs(gap) < NEAR_TIE else ("A" if gap > 0 else "B")
        shown_gap, conf = abs(gap), confidence(abs(gap))
    ca, cb = _components(sa), _components(sb)
    fa, fb = list(dict.fromkeys(sa.flags)), list(dict.fromkeys(sb.flags))
    reasons = compare_reasons(ca, cb, works[0].skills, works[1].skills, winner, round(100 * shown_gap),
                              lang=req.jd.language, tiers=(sa.tier, sb.tier), flags=(fa, fb))
    return CompareResponse(
        winner=winner, components=CompareComponents(a=ca, b=cb), reasons=reasons, confidence=conf,
        flags={"a": fa, "b": fb},
        missing_must_have={"a": _missing(jd.must_have, works[0])[0], "b": _missing(jd.must_have, works[1])[0]},
    )
