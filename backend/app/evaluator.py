"""AI components for the POC (SOW-09): session evaluator (report v2), roll-up, follow-up.

Tables: none directly — pure functions over the ctx built by services.evidence_ctx.

  ctx {type, mode, oa | answers+asked | transcript+segments+notes+scorecards, events}
     │
     ├─ ai_assist on  ─▶ evaluate()  ─▶ report v2 {score, verdict_hint, items[evidence t], competencies,
     │                                             stations?, oa?, integrity (null for an unproctored Phase 2), integrity_note}
     └─ ai_assist off ─▶ manual()    ─▶ facts only (OA automatic score kept), no AI score / narrative
  phases[] ─▶ rollup()  ─▶ {summary, recommendation hire|hold|reject, risks, integrity_overview}
  question + expected + answer ─▶ followup() ─▶ one question | None   (budget enforced by the caller)

Deterministic by default (source = "mock"). With LLM_BASE_URL set, an OpenAI-compatible
POST /chat/completions writes the narrative / follow-up; scores always come from code here.
"""
import logging
import re
import time
from collections import Counter
from datetime import datetime, timezone

import httpx

from . import config

log = logging.getLogger("evaluator")

KIND_LABEL = {
    "gaze_away": "look-away", "multiple_faces": "extra face", "phone_detected": "phone",
    "tab_switch": "page leave", "secondary_monitor": "second screen", "device_change": "device change",
    "key_shortcut": "shortcut", "paste_large": "large paste",
    "video_frozen": "frozen video", "face_absent": "face absent", "recording_gap": "recording gap",
    "speech_during_oa": "speech during the test", "other_voice": "other voice", "gaze_down_sustained": "long look-down",
    "gaze_down": "look-down", "low_light": "low light",
}
# Personal topics a follow-up must never raise (#19). Whole words only: "age" must not catch "page", "manage",
# "language"; "health" must not catch a "health check" / "health probe" / "health endpoint".
FORBIDDEN = re.compile(
    r"\b(?:age|aged|married|marriage|family|religion|religious|salary|salaries|pregnan\w*|how old"
    r"|health(?!\s*(?:-\s*)?(?:check|probe|endpoint))"
    r"|tuổi|gia đình|tôn giáo|lương)\b",
    re.IGNORECASE)


def forbidden(text: str) -> bool:
    """True when ``text`` raises a personal topic (whole-word match)."""
    return FORBIDDEN.search(text or "") is not None


def llm(messages: list[dict], max_tokens: int = 300, timeout: float = 20) -> str | None:
    if not config.LLM_BASE_URL:
        return None
    try:
        r = httpx.post(f"{config.LLM_BASE_URL.rstrip('/')}/chat/completions", timeout=timeout,
                       headers={"Authorization": f"Bearer {config.LLM_API_KEY}"} if config.LLM_API_KEY else {},
                       json={"model": config.LLM_MODEL, "messages": messages, "temperature": 0.3,
                             "max_tokens": max_tokens})
        r.raise_for_status()
        return r.json()["choices"][0]["message"]["content"].strip()
    except Exception as e:  # noqa: BLE001 — every AI failure falls back
        log.warning("llm failed: %s", e)
        return None


FOLLOWUP_BRIDGE_TIMEOUT = 6    # seconds: the candidate waits for this answer (bridge + old LLM call together)
FOLLOWUP_SLOW_AFTER = 1.5      # seconds: a failed bridge call slower than this leaves no room for the old LLM call
EVALUATE_BRIDGE_TIMEOUT = 180  # seconds: a background job
# The server video check's time budget scales with the video; ai-services clamps and uses the same formula
# (bridge_router.analyze_budget_s). The backend sends its budget along and waits PROCTOR_TIMEOUT_EXTRA_S longer, so the
# route answers 503 before the backend gives up. ~0.15 s per video second was measured on 2 pinned CPUs; since the
# D-FINE-S phone model (30/11) ~0.27 s (see ai-services bridge_router).
PROCTOR_BUDGET_BASE_S = 120.0
PROCTOR_BUDGET_PER_VIDEO_S = 0.35
PROCTOR_BUDGET_MIN_S = 300.0
PROCTOR_BUDGET_MAX_S = 2700.0
PROCTOR_TIMEOUT_EXTRA_S = 60.0
PROCTOR_RETRY_DETAILS = ("busy", "timeout")  # 503 details of the route worth a later retry ("too_slow" is not)


def proctor_budget_s(video_s: float) -> float:
    """clamp(120 + 0.35 x video seconds, 300, 2700): the route's whole budget for one phase, queue time included."""
    return min(PROCTOR_BUDGET_MAX_S, max(PROCTOR_BUDGET_MIN_S,
                                         PROCTOR_BUDGET_BASE_S + PROCTOR_BUDGET_PER_VIDEO_S * max(0.0, video_s)))


def _bridge(path: str, payload: dict, timeout: float) -> tuple[dict | None, bool]:
    """POST to the AI bridge (ai-services /api/v1/bridge<path>). Returns (data, slow).

    data is the JSON object of a 2xx reply, else None (bridge off, 204, non-2xx, bad JSON, any error). slow is True only
    after a timeout (a fast failure such as a refused connection is not slow: the old code can still run in time). Logs carry the route and the error type only, never candidate text."""
    data, slow, _ = _bridge_detail(path, payload, timeout)
    return data, slow


def _bridge_detail(path: str, payload: dict, timeout: float) -> tuple[dict | None, bool, str | None]:
    """`_bridge` plus, for a 503, the reply's `detail` when it is a short string (for example "busy"), else None."""
    if not (config.AI_SERVICES_URL and config.AI_BRIDGE_KEY):
        return None, False, None
    try:
        r = httpx.post(f"{config.AI_SERVICES_URL.rstrip('/')}/api/v1/bridge{path}", json=payload, timeout=timeout,
                       headers={"X-Service-Key": config.AI_BRIDGE_KEY})
        if r.status_code == 204:
            log.info("bridge %s: no report (204)", path)
            return None, False, None
        if not 200 <= r.status_code < 300:
            detail = None
            if r.status_code == 503:
                try:
                    body = r.json()
                    detail = body.get("detail") if isinstance(body, dict) else None
                except Exception:  # noqa: BLE001 — not JSON
                    detail = None
                detail = detail if isinstance(detail, str) and len(detail) <= 40 else None
            log.warning("bridge %s failed: status %s%s", path, r.status_code, f" ({detail})" if detail else "")
            return None, False, detail
        data = r.json()
        if not isinstance(data, dict):
            log.warning("bridge %s failed: reply is not an object", path)
            return None, False, None
        return data, False, None
    except httpx.TimeoutException as e:  # connect / read / write / pool timeout: the wait is already spent
        log.warning("bridge %s failed: %s", path, type(e).__name__)
        return None, True, None
    except Exception as e:  # noqa: BLE001 — every bridge failure falls back; the message may hold candidate text
        log.warning("bridge %s failed: %s", path, type(e).__name__)
        return None, False, None


def _words(s: str) -> list[str]:
    return re.findall(r"\w+", (s or "").lower())


def _verdict(score: float | None) -> str | None:
    if score is None:
        return None
    return "pass" if score >= 70 else "borderline" if score >= 50 else "fail"


def server_rejected(kind: str, details: dict | None) -> bool:
    """A browser event the server video check took back (#33, the user's call on 29/11): an extra face that was a still
    picture (server_static), or a look-away / extra face the server did not see (server_check "not_seen"). Listed, never
    counted, here and in the risk brain (ai-services proctor/risk.py drops the same ones), so HR reads one number."""
    d = details or {}
    if d.get("source") == "server":  # as the brain's _from_server: an Orchestrator checkpoint is judged like the browser's
        return False
    return ((kind == "multiple_faces" and bool(d.get("server_static")))
            or (kind in ("gaze_away", "multiple_faces") and d.get("server_check") == "not_seen"))


def integrity_block(events: list[dict], server_checking: bool = False, not_checked=()) -> tuple[dict, str]:
    """Integrity part of a report. server_checking: the server video check is still running. not_checked: what the
    server check could not cover (e.g. server_video, server_audio, server_voice), merged with the browser's list."""
    counted = [e for e in events if e["counted"] and e["review_status"] != "dismissed"]
    # a stale server event stays visible, it is not counted; nor is a browser event the server took back
    live = [e for e in counted if not e["details"].get("stale") and not server_rejected(e["kind"], e["details"])]
    counts = Counter(e["kind"] for e in live)
    block = {"total": len(live), "counts": dict(counts),
             "confirmed": sum(1 for e in counted if e["review_status"] == "confirmed"),  # a stale one still feeds this
             "unreviewed": sum(1 for e in live if e["review_status"] == "unreviewed"),
             "not_checked": sorted({e["details"].get("detector", "?") for e in events if e["kind"] == "detection_unsupported"}
                                   | set(not_checked)),
             "server_checking": bool(server_checking)}
    if not live:
        return block, "No moments flagged for review."
    parts = ", ".join(f"{n} {KIND_LABEL.get(k, k)}{'s' if n > 1 else ''}" for k, n in counts.most_common())
    return block, f"{len(live)} moments flagged for review ({parts})."


# ─── risk brain (ai-services POST /api/v1/bridge/integrity, #32/#33) ─────────────────────────────────────────────────

RISK_TIMEOUT = 3  # seconds: pure rules over the event log, it answers at once; any failure keeps the block above as is
RISK_LEVELS = ("low", "insufficient", "medium", "high")  # the roll-up's order: "not enough data" outranks "low"
RISK_LABEL = {"low": "low", "insufficient": "not enough data", "medium": "medium", "high": "high"}
# the only `details` keys that cross the bridge (contract, Bridge POST /integrity): never a device label (it can carry a
# person's name), a free text or a list of devices
RISK_DETAIL_KEYS = ("detector", "key", "reason", "stale", "duplicate_of", "server_check", "server_static", "internal",
                    "inventory", "source")


def risk(req: dict) -> dict | None:
    """The brain's verdict for one phase: {level, provisional, reasons, findings, coverage, note, alert}, or None (bridge off,
    error, timeout, 413 / 422, unusable reply). It never changes a score or a recommendation; HR decides."""
    data, _ = _bridge("/integrity", req, RISK_TIMEOUT)
    if data is None:
        return None
    level, note = data.get("level"), data.get("note")
    findings, reasons, cov = data.get("findings"), data.get("reasons"), data.get("coverage")
    if (level not in RISK_LEVELS or not isinstance(findings, list) or not isinstance(reasons, list)
            or not isinstance(cov, dict) or not isinstance(note, str)):
        log.warning("bridge /integrity failed: unusable reply")
        return None
    keep = []
    for f in findings:
        if not isinstance(f, dict) or f.get("level") not in ("medium", "high"):
            continue
        t = f.get("t")
        keep.append({"rule": str(f.get("rule") or ""), "level": f["level"], "text": str(f.get("text") or ""),
                     "event_ids": [str(x) for x in f.get("event_ids") or [] if isinstance(x, str)],
                     "t": float(t) if isinstance(t, (int, float)) and not isinstance(t, bool) else None})
    return {"level": level, "provisional": bool(data.get("provisional")),
            "reasons": [str(x) for x in reasons if isinstance(x, str)][:5], "findings": keep,
            "coverage": {"checked": [str(x) for x in cov.get("checked") or []],
                         "not_checked": [str(x) for x in cov.get("not_checked") or []]},
            "note": note, "alert": str(data.get("alert") or "")[:2000]}  # alert: live calls only ("" after the phase)


def _coverage(expected: str, answer: str) -> tuple[list[str], list[str]]:
    points = [p.strip(" -•") for p in re.split(r"[;\n•]|\. ", expected or "") if p.strip(" -•")]
    aw = set(_words(answer))
    covered, missed = [], []
    for p in points:
        keys = [w for w in _words(p) if len(w) >= 5] or _words(p)
        hit = sum(1 for k in keys if k in aw)
        (covered if keys and hit / len(keys) >= 0.34 else missed).append(p)
    return covered, missed


def _score_answer(text: str, expected: str) -> tuple[int, list, list]:
    n = len(_words(text))
    covered, missed = _coverage(expected, text)
    base = min(6.0, n / 10)
    cov = 4.0 * (len(covered) / max(1, len(covered) + len(missed))) if expected else min(4.0, n / 20)
    return round(min(10, base + cov)), covered, missed


def _quote(text: str, n: int = 180) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= n else text[:n].rsplit(" ", 1)[0] + "…"


def _narrative(kind: str, facts: str, lang: str, fallback: str) -> tuple[str, str]:
    out = llm([{"role": "system", "content": "You write a 2-3 sentence neutral hiring evaluation summary. "
                "Never call the candidate a cheater; never mention integrity. Language: " + ("Vietnamese" if lang == "vi" else "English")},
               {"role": "user", "content": f"{kind} phase facts:\n{facts}"}])
    return (out, "ai") if out else (fallback, "mock")


# integrity data: kept out of the grader's ctx (a proctored phase is graded the same as one that is not)
_NOT_FOR_GRADER = ("events", "proctored", "server_checking", "server_not_checked")


def _integrity(ctx: dict) -> tuple[dict | None, str]:
    """The report's integrity part: Phase 1/3 always; Phase 2 only when proctored (ctx["proctored"], services)."""
    if ctx["type"] == "screening" and not ctx.get("proctored"):
        return None, "Not proctored."
    return integrity_block(ctx.get("events", []), ctx.get("server_checking", False), ctx.get("server_not_checked", ()))


def _bridge_screening(ctx: dict) -> dict | None:
    """The Inspector's screening grade through the bridge, or None (the caller grades it). The verdict stays ours."""
    sent = {k: v for k, v in ctx.items() if k not in _NOT_FOR_GRADER}  # integrity marks never leave the backend
    # decision 1A: the candidate's name (the room transcript's speaker) never leaves the backend; a copy, ctx is not changed
    sent["transcript"] = [{**ln, "speaker": None} if isinstance(ln, dict) and ln.get("role") == "candidate" else ln
                          for ln in ctx.get("transcript") or []]
    rep, _ = _bridge("/evaluate", sent, EVALUATE_BRIDGE_TIMEOUT)
    if rep is None:
        return None
    score = rep.get("score")
    if isinstance(score, bool) or not isinstance(score, (int, float)) or not isinstance(rep.get("items"), list):
        log.warning("bridge /evaluate failed: unusable report")
        return None
    rep["verdict_hint"] = _verdict(score)
    rep["integrity"], rep["integrity_note"] = _integrity(ctx)
    return rep


def evaluate(ctx: dict) -> dict:
    """ctx: {type, mode, language, position, oa, questions, answers, transcript, asked, segments, notes,
    scorecards, events}. Returns report v2."""
    t = ctx["type"]
    if t == "screening":
        bridged = _bridge_screening(ctx)
        if bridged is not None:
            return bridged
    rep: dict = {"version": 2, "session_type": t, "mode": ctx["mode"], "items": [], "strengths": [], "concerns": [],
                 "competencies": {}, "generated_at": datetime.now(timezone.utc).isoformat(), "max_score": 100}
    if t == "oa":
        oa = ctx.get("oa") or {}
        score = oa.get("score")
        topics: dict[str, list[int]] = {}
        for q in oa.get("quiz", []):
            topics.setdefault(q["topic"] or "general", []).append(1 if q["correct"] else 0)
        for topic, hits in topics.items():
            s = round(10 * sum(hits) / len(hits))
            rep["items"].append({"label": f"Quiz · {topic}", "score": s, "comment": f"{sum(hits)}/{len(hits)} correct", "asked": True, "evidence": []})
            (rep["strengths"] if s >= 7 else rep["concerns"] if s < 5 else []).append(f"Quiz topic {topic}: {sum(hits)}/{len(hits)}")
        for c in oa.get("coding", []):
            s = round(10 * c["ratio"])
            rep["items"].append({"label": f"Task · {c['title']}", "score": s, "asked": True, "evidence": [],
                                 "comment": f"{c['passed']}/{c['total']} tests in {c['language']} · {c.get('runs', 0)} runs"
                                 + (" · compile error" if not c.get("compiled", True) else "")})
            (rep["strengths"] if s >= 8 else rep["concerns"] if s < 5 else []).append(f"{c['title']}: {c['passed']}/{c['total']} tests ({c['language']})")
        qz = oa.get("quiz_pct")
        cd = oa.get("coding_pct")
        facts = f"score {score}; quiz {qz}%; coding {cd}%; weak: {rep['concerns']}"
        fallback = (f"Automatic score {score}/100 (quiz {qz if qz is not None else '—'}%, coding "
                    f"{cd if cd is not None else '—'}%). " + (f"Weak areas: {'; '.join(rep['concerns'][:3])}." if rep["concerns"] else "No weak area stood out."))
        rep["summary"], rep["source"] = _narrative("Online assessment", facts, ctx["language"], fallback)
        rep["oa"] = {"quiz": {"correct": sum(1 for q in oa.get("quiz", []) if q["correct"]), "total": len(oa.get("quiz", []))},
                     "coding": [{k: c[k] for k in ("task_id", "title", "language", "passed", "total")} for c in oa.get("coding", [])]}
        rep["competencies"] = {"problem_solving": round((cd or 0) / 10), "technical_depth": round((qz or 0) / 10)}
    elif t == "screening":
        scores = []
        by_q = {a["question_id"]: a for a in ctx.get("answers", [])}
        lines = ctx.get("transcript", [])
        asked = ctx.get("asked", {})
        order = sorted(asked.items(), key=lambda kv: kv[1])
        for q in ctx.get("questions", []):
            text, t0 = "", None
            followups = []
            if ctx["mode"] == "ai_led":
                a = by_q.get(q["id"])
                if a:
                    text, t0 = a["text"], a.get("t")
                f = by_q.get(f"{q['id']}#f1")
                if f:
                    followups.append({"question": f["question_text"], "answer": f["text"]})
                    text = (text + " " + f["text"]).strip()
                was_asked = a is not None
            else:  # human: align candidate lines between this tick and the next one
                was_asked = q["id"] in asked
                if was_asked:
                    start = asked[q["id"]]
                    nxt = [v for _, v in order if v > start]
                    end = min(nxt) if nxt else float("inf")
                    seg = [ln for ln in lines if ln["role"] == "candidate" and start <= ln["t"] < end]
                    text = " ".join(ln["text"] for ln in seg)
                    t0 = seg[0]["t"] if seg else start
            if not was_asked:
                rep["items"].append({"label": q["text"][:90], "score": None, "asked": False, "comment": "Not asked", "evidence": []})
                continue
            s, cov, miss = _score_answer(text, q.get("expected", ""))
            if not text.strip():
                s = 0
            scores.append(s)
            rep["items"].append({"label": q["text"][:90], "score": s, "asked": True, "tag": q.get("tag"),
                                 "comment": "No answer captured" if not text.strip() else f"{len(_words(text))} words",
                                 "evidence": [{"text": _quote(text), "t": t0}] if text.strip() else [],
                                 "expected_covered": cov, "expected_missed": miss, "followups": followups})
            if s >= 8:
                rep["strengths"].append(f"Strong answer: {q['text'][:60]}")
            elif s <= 4:
                rep["concerns"].append(f"Thin answer: {q['text'][:60]}")
        score = round(10 * sum(scores) / len(scores)) if scores else None
        beh = [i["score"] for i in rep["items"] if i.get("tag") == "behavioral" and i["score"] is not None]
        qa = [i["score"] for i in rep["items"] if i.get("tag") == "qa" and i["score"] is not None]
        avg = lambda xs: round(sum(xs) / len(xs)) if xs else None  # noqa: E731
        rep["competencies"] = {"communication": avg(scores), "technical_depth": avg(qa), "behavioural": avg(beh)}
        fallback = (f"{len(scores)} questions answered, average {avg(scores)}/10." if scores else "No answers were captured.")
        rep["summary"], rep["source"] = _narrative("Screening", f"items: {[(i['label'], i['score']) for i in rep['items']]}", ctx["language"], fallback)
    else:  # interview with stations
        lines = ctx.get("transcript", [])
        cards = ctx.get("scorecards", [])
        stations = []
        for s in ctx.get("segments", []):
            st, en = s["t0"], s["t1"] or float("inf")
            slice_ = [ln for ln in lines if st <= ln["t"] < en]
            stations.append({**{k: s[k] for k in ("order", "kind", "problem_title", "present", "notepad_language")},
                             "duration_min": round(((s["t1"] or s["t0"]) - s["t0"]) / 60, 1),
                             "transcript": slice_[:200], "notepad": s["notepad_text"][:6000],
                             "notes": [n for n in ctx.get("notes", []) if n["segment_id"] == s["id"]],
                             "ai_comment": (f"{len(slice_)} transcript lines" + (f"; notepad {len(s['notepad_text'].splitlines())} lines" if s["kind"] == "coding" else ""))})
        rating_vals = [v for c in cards for v in c["ratings"].values() if isinstance(v, (int, float))]
        cand_words = sum(len(_words(ln["text"])) for ln in lines if ln["role"] == "candidate")
        score = round(20 * sum(rating_vals) / len(rating_vals)) if rating_vals else (min(80, 30 + cand_words // 15) if lines else None)
        rep["stations"] = stations
        rep["scorecards"] = cards
        rep["workspace"] = ctx.get("scratch") or {}
        for c in cards:
            for comp, v in c["ratings"].items():
                rep["competencies"].setdefault(comp, [])
                rep["competencies"][comp].append(v)
        rep["competencies"] = {k: round(2 * sum(v) / len(v)) for k, v in rep["competencies"].items()}
        recs = ", ".join(f"{c['author']}: {c['recommendation'].replace('_', ' ')}" for c in cards) or "no scorecards yet"
        fallback = f"{len(stations)} stations; interviewers — {recs}."
        rep["summary"], rep["source"] = _narrative("Panel interview", fallback, ctx["language"], fallback)
    rep["score"] = rep["overall_score"] = score
    rep["verdict_hint"] = _verdict(score)
    rep["integrity"], rep["integrity_note"] = _integrity(ctx)
    return rep


def manual(ctx: dict) -> dict:
    """AI assistance off: facts only, no AI score or narrative; HR evaluates by hand."""
    t = ctx["type"]
    rep = {"version": 2, "session_type": t, "mode": ctx["mode"], "source": "off", "items": [], "strengths": [],
           "concerns": [], "competencies": {}, "max_score": 100, "generated_at": datetime.now(timezone.utc).isoformat(),
           "summary": "AI assistance is off for this phase — evaluate from the evidence below."}
    score = None
    if t == "oa":  # the automatic test score is grading, not AI
        oa = ctx.get("oa") or {}
        score = oa.get("score")
        rep["oa"] = {"quiz": {"correct": sum(1 for q in oa.get("quiz", []) if q["correct"]), "total": len(oa.get("quiz", []))},
                     "coding": [{k: c[k] for k in ("task_id", "title", "language", "passed", "total")} for c in oa.get("coding", [])]}
    elif t == "interview":
        rep["scorecards"] = ctx.get("scorecards", [])
        rep["workspace"] = ctx.get("scratch") or {}
        rep["stations"] = [{**{k: s[k] for k in ("order", "kind", "problem_title", "present", "notepad_language")},
                            "duration_min": round(((s["t1"] or s["t0"]) - s["t0"]) / 60, 1), "notepad": s["notepad_text"][:6000],
                            "notes": [n for n in ctx.get("notes", []) if n["segment_id"] == s["id"]], "transcript": []}
                           for s in ctx.get("segments", [])]
    rep["score"] = rep["overall_score"] = score
    rep["verdict_hint"] = None
    rep["integrity"], rep["integrity_note"] = _integrity(ctx)
    return rep


# ─── OA code review (ai-services POST /api/v1/bridge/code-review, #78) ───────────────────────────────────────────────
#   report written (our score) ─▶ services.run_code_review (background, no lock, 2 at once) ─▶ code_reviews() ─▶ bridge
#     ─ reviews ─▶ with_code_reviews(report) ─▶ report.oa.coding[i].ai_review   (no score, column or verdict changes)
#     ─ off / 204 / error / timeout ─▶ nothing written: the report stays as it was
CODE_REVIEW_BRIDGE_TIMEOUT = 120  # seconds: a background job; the route answers 503 after 110 s
_REVIEW_TEXT_KEYS = ("approach", "quality", "failure_cause")
_REVIEW_MAX_CHARS = 2000


def _review_text(value) -> str:
    return value[:_REVIEW_MAX_CHARS] if isinstance(value, str) else ""


def code_reviews(payload: dict) -> dict[str, dict] | None:
    """The Inspector's review per OA task id: {task_id: {approach, quality, failure_cause, snippets[{code, note}]}}, or
    None (bridge off, nothing to review, any failure). Only these keys are kept from the reply, as strings: nothing in
    it can carry a score."""
    data, _ = _bridge("/code-review", payload, CODE_REVIEW_BRIDGE_TIMEOUT)
    rows = data.get("reviews") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        if data is not None:
            log.warning("bridge /code-review failed: unusable reply")
        return None
    out: dict[str, dict] = {}
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("task_id"), str) or row["task_id"] in out:
            continue
        snippets = [{"code": _review_text(s.get("code")), "note": _review_text(s.get("note"))}
                    for s in row.get("snippets") or [] if isinstance(s, dict) and _review_text(s.get("code")).strip()]
        review = {**{k: _review_text(row.get(k)) for k in _REVIEW_TEXT_KEYS}, "snippets": snippets[:3]}
        if any(review[k] for k in _REVIEW_TEXT_KEYS) or snippets:
            out[row["task_id"]] = review
    return out or None


def code_reviews_in(report: dict | None) -> dict[str, dict]:
    """The reviews ``report`` already holds, by task id (``with_code_reviews`` in reverse)."""
    rows = ((report or {}).get("oa") or {}).get("coding") if isinstance(report, dict) else None
    if not isinstance(rows, list):
        return {}
    return {c["task_id"]: c["ai_review"] for c in rows
            if isinstance(c, dict) and isinstance(c.get("ai_review"), dict) and "task_id" in c}


def with_code_reviews(report: dict, reviews: dict[str, dict], key: str | None = None) -> dict:
    """A copy of ``report`` whose ``oa.coding`` rows carry their task's ``ai_review``, and ``oa.code_review_of`` = ``key``
    (which code they review, services.code_review_key); every other key (the score, the verdict hint, the items, the
    competencies) is left as it is. A report with no ``oa.coding`` is returned unchanged."""
    oa = report.get("oa")
    if not isinstance(oa, dict) or not isinstance(oa.get("coding"), list):
        return report
    coding = [{**c, "ai_review": reviews[c["task_id"]]} if isinstance(c, dict) and c.get("task_id") in reviews else c
              for c in oa["coding"]]
    return {**report, "oa": {**oa, "coding": coding, **({"code_review_of": key} if key else {})}}


def code_review_of(report: dict | None) -> str | None:
    """Which code the reviews of ``report`` were written for (``with_code_reviews``'s ``key``), or None."""
    oa = (report or {}).get("oa") if isinstance(report, dict) else None
    return oa.get("code_review_of") if isinstance(oa, dict) else None


def rollup(phases: list[dict], language: str) -> dict:
    risks, confirmed, unreviewed = [], 0, 0
    fails = [p for p in phases if p.get("hr_decision") == "fail"]
    scored = [p["score"] for p in phases if p.get("score") is not None]
    for p in phases:
        integ = p.get("integrity") or {}
        confirmed += integ.get("confirmed", 0)
        unreviewed += integ.get("unreviewed", 0)
        if p.get("status") == "skipped":
            risks.append(f"Phase {p['order']} skipped: {p.get('skipped_reason')}")
        if p.get("score") is not None and p["score"] < 50:
            risks.append(f"Phase {p['order']} ({p['type']}) scored {p['score']}/100")
    if confirmed:
        risks.insert(0, f"{confirmed} integrity flag(s) confirmed by HR")
    # the risk brain (#33): highest level across the phases and the unreviewed moments a high finding points at; it
    # never changes the recommendation below (HR decides)
    levels = [p["risk_level"] for p in phases if p.get("risk_level") in RISK_LEVELS]
    risk_level = max(levels, key=RISK_LEVELS.index) if levels else None
    high_unreviewed = sum(int(p.get("risk_high_unreviewed") or 0) for p in phases)
    if risk_level == "high":
        risks.append("High integrity risk in phase " + ", ".join(str(p["order"]) for p in phases if p.get("risk_level") == "high")
                     + (f": {high_unreviewed} high-risk moment(s) not reviewed" if high_unreviewed else " (reviewed by HR)"))
    if fails:
        rec = "reject"
    elif scored and min(scored) >= 70 and not confirmed and all(p.get("hr_decision") in ("pass", None) for p in phases if p.get("status") != "skipped"):
        rec = "hire"
    else:
        rec = "hold"
    avg = round(sum(scored) / len(scored)) if scored else None
    fallback = (f"Across {len(phases)} phases the average score is {avg if avg is not None else '—'}/100. "
                f"{'HR failed phase ' + ', '.join(str(p['order']) for p in fails) + '. ' if fails else ''}"
                f"Suggested: {rec}.")
    text = llm([{"role": "system", "content": "Summarise a candidate's three hiring phases in 3 sentences. Suggest, never decide."},
                {"role": "user", "content": str([{k: p.get(k) for k in ('order', 'type', 'status', 'score', 'summary', 'hr_evaluation', 'hr_decision')} for p in phases])}])
    return {"summary": text or fallback, "recommendation": rec, "risks": risks,
            "integrity_overview": f"{confirmed} confirmed, {unreviewed} unreviewed" + (
                f"; risk {RISK_LABEL[risk_level]}" if risk_level else "") + (
                f", {high_unreviewed} high-risk moment(s) not reviewed" if high_unreviewed else "") + (
                " (Phase 2 not proctored)" if any(p.get("type") == "screening" and not p.get("proctored", False)
                                                  for p in phases) else ""),
            "risk_level": risk_level, "risk_high_unreviewed": high_unreviewed,
            "phases_considered": [p["order"] for p in phases if p.get("status") in ("done", "skipped")],
            "source": "ai" if text else "mock", "generated_at": datetime.now(timezone.utc).isoformat()}


def followup(question: dict, answer: str, lang: str, position: str | None = None) -> str | None:
    """One short follow-up or None (SOW-05 §3.2). Rule-breaking replies are dropped.

    With the AI bridge on, its decision wins (a question, or a deliberate "none"). When it is unavailable or fails, the
    code below runs unchanged, but its LLM call only gets what is left of the 6 s. After a bridge timeout, or a failed
    bridge call that already took over 1.5 s, only its non-LLM tail runs (no second wait)."""
    words = _words(answer)
    if not words:
        return None
    t0 = time.monotonic()
    reply, slow = _bridge("/followup", {"question": {k: question.get(k) for k in ("id", "text", "expected", "tag")},
                                        "answer": answer, "lang": lang, "position": position}, FOLLOWUP_BRIDGE_TIMEOUT)
    elapsed = time.monotonic() - t0
    if reply is not None and reply.get("reason") == "decided":
        kind, text = reply.get("kind"), reply.get("text")
        if kind == "none":
            return None
        if kind in ("follow_up", "encourage") and isinstance(text, str) and text.strip():
            return text.strip()
        log.warning("bridge /followup failed: unusable decision")
    if slow or elapsed > FOLLOWUP_SLOW_AFTER:
        return _followup_fixed(question, answer, lang, words)
    out = llm([{"role": "system", "content": "You are a screening interviewer. Given a question, what a good answer covers, "
                "and the candidate's answer, reply with ONE short follow-up question (max 25 words) that deepens THIS answer, "
                "or exactly NONE if the answer already covers it. No personal topics, no hints, no praise. Language: "
                + ("Vietnamese" if lang == "vi" else "English")},
               {"role": "user", "content": f"Question: {question['text']}\nGood answer covers: {question.get('expected', '')}\nAnswer: {answer}"}],
              max_tokens=60, timeout=max(0.5, FOLLOWUP_BRIDGE_TIMEOUT - elapsed))
    if out is not None:
        if out.strip().upper().startswith("NONE") or len(_words(out)) > 30 or forbidden(out):
            return None
        return out.strip()
    return _followup_fixed(question, answer, lang, words)


def _followup_fixed(question: dict, answer: str, lang: str, words: list[str]) -> str | None:
    """No LLM: the coverage check, then the fixed line."""
    covered, missed = _coverage(question.get("expected", ""), answer)
    if len(words) >= 40 and not missed:
        return None
    if lang == "vi":
        return "Bạn có thể kể một ví dụ cụ thể hơn từ trải nghiệm đó không?"
    return "Could you give a concrete example from that experience?"
