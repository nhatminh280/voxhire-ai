"""Turn a model's answer into a safe report; build the deterministic parts and fallbacks.

Everything here is pure (no I/O, no LLM): JSON extraction from a chatty
answer, score clamping (0-100), list / text limits, the SOW-04 rule that an
integrity flag is evidence for a human and never a verdict, the integrity
notes (always written by code, never by the model) and the reports used when
the model is unavailable.
"""

from __future__ import annotations

import json
import math
import re
from typing import Any

from app.schemas.session_report import (
    IntegrityInput,
    ReportItem,
    RollupRequest,
    RollupResponse,
    SessionReportRequest,
    SessionReportResponse,
)

UNAVAILABLE = "AI evaluation unavailable"
PASS_AT, BORDERLINE_AT = 70, 50  # score thresholds of the verdict hint (0-100)
MAX_LIST, MAX_ITEMS = 6, 12
MAX_LINE, MAX_SUMMARY = 300, 1500

# SOW-04 D7: flags are evidence for a human. A model sentence that calls the
# candidate a cheat (or the like) is dropped, whatever the model was told.
_VERDICT_WORDS = re.compile(
    r"\bcheat\w*|\bdishonest\w*|\bfraud\w*|\bplagiar\w*|\bdeceiv\w*|\bdeception\b"
    r"|gian lận|gian dối|lừa đảo|đạo văn|quay cóp|lừa dối",
    re.IGNORECASE,
)
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")
_NUMBER = re.compile(r"(-?\d+(?:[.,]\d+)?)\s*(?:/\s*(\d+(?:[.,]\d+)?))?")
_THINK = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_TRAILING_COMMA = re.compile(r",\s*([}\]])")

_VERDICTS = {
    "pass": "pass", "passed": "pass", "hire": "pass", "strong": "pass", "yes": "pass",
    "borderline": "borderline", "maybe": "borderline", "hold": "borderline", "mixed": "borderline",
    "fail": "fail", "failed": "fail", "reject": "fail", "no": "fail", "weak": "fail",
}
_RECOMMENDATIONS = {
    "hire": "hire", "strong hire": "hire", "proceed": "hire", "pass": "hire", "yes": "hire",
    "offer": "hire", "hold": "hold", "maybe": "hold", "borderline": "hold", "undecided": "hold",
    "reject": "reject", "no hire": "reject", "no": "reject", "fail": "reject", "decline": "reject",
}
_KIND_LABELS = {
    "tab_switch": ("tab switch", "chuyển tab"),
    "gaze_away": ("looking away", "nhìn ra ngoài"),
    "multiple_faces": ("more than one face", "nhiều khuôn mặt"),
    "phone_detected": ("phone in view", "có điện thoại"),
    "secondary_monitor": ("second screen", "màn hình phụ"),
    "device_change": ("device change", "đổi thiết bị"),
    "key_shortcut": ("keyboard shortcut", "phím tắt"),
}
_PHASE_LABELS = {
    "oa": ("OA", "OA"), "screening": ("Screening", "Sàng lọc"),
    "technical": ("Interview", "Phỏng vấn"),
}


def language_of(raw: str | None) -> str:
    """``"vi"`` or ``"en"`` (the report's language)."""
    return "vi" if str(raw or "").strip().lower().startswith("vi") else "en"


# --- JSON from a model's answer ---------------------------------------------------------


def _objects(text: str):
    """Every balanced ``{...}`` span of ``text`` (string-aware), outermost first."""
    for start, ch in enumerate(text):
        if ch != "{":
            continue
        depth, in_string, escaped = 0, False, False
        for end in range(start, len(text)):
            c = text[end]
            if in_string:
                if escaped:
                    escaped = False
                elif c == "\\":
                    escaped = True
                elif c == '"':
                    in_string = False
            elif c == '"':
                in_string = True
            elif c == "{":
                depth += 1
            elif c == "}":
                depth -= 1
                if depth == 0:
                    yield text[start:end + 1]
                    break


def extract_json(text: str | None) -> dict | None:
    """The first JSON object in a model's answer: code fences, ``<think>`` blocks, prose
    around it and trailing commas are tolerated; None when there is none."""
    if not text:
        return None
    cleaned = _THINK.sub("", text)
    for candidate in _objects(cleaned):
        for attempt in (candidate, _TRAILING_COMMA.sub(r"\1", candidate)):
            try:
                value = json.loads(attempt)
            except ValueError:
                continue
            if isinstance(value, dict):
                return value
    return None


# --- clamping -----------------------------------------------------------------------------


def clamp_score(value: Any) -> int | None:
    """A 0-100 integer from a number or a string ("85", "8.5/10", "72%"); None if none."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        number = float(value)
    else:
        match = _NUMBER.search(str(value))
        if not match:
            return None
        number = float(match.group(1).replace(",", "."))
        if match.group(2):
            denominator = float(match.group(2).replace(",", "."))
            if denominator <= 0:
                return None
            number = number / denominator * 100
    if math.isnan(number) or math.isinf(number):
        return None
    return round(min(100.0, max(0.0, number)))


def verdict_for(score: int | None) -> str:
    """The hint a score alone suggests (no score: a human must look)."""
    if score is None:
        return "borderline"
    return "pass" if score >= PASS_AT else "borderline" if score >= BORDERLINE_AT else "fail"


def normalize_verdict(value: Any, score: int | None) -> str:
    """The model's hint when it is one of ours and agrees with its score, else the score's."""
    hint = _VERDICTS.get(" ".join(str(value or "").lower().split()))
    if hint is None:
        return verdict_for(score)
    if score is not None and ((hint == "pass" and score < BORDERLINE_AT)
                              or (hint == "fail" and score >= PASS_AT)):
        return "borderline"  # the hint contradicts the score: let a human weigh it
    return hint


def has_verdict_words(text: str) -> bool:
    return bool(_VERDICT_WORDS.search(text))


def clean_text(value: Any, limit: int = MAX_LINE) -> str:
    """One line of model text, whitespace collapsed, capped."""
    if value is None or isinstance(value, dict | list):
        return ""
    text = " ".join(str(value).split())
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def clean_summary(value: Any) -> str:
    """The summary without any sentence that reads as an integrity verdict."""
    text = clean_text(value, MAX_SUMMARY)
    return " ".join(s for s in _SENTENCE_END.split(text) if s and not has_verdict_words(s))


def clean_list(value: Any, limit: int = MAX_LIST) -> list[str]:
    """Short strings from a model list; verdict-like or empty entries dropped."""
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list):
        return []
    out = []
    for entry in value:
        text = clean_text(entry)
        if text and not has_verdict_words(text) and text not in out:
            out.append(text)
    return out[:limit]


def clean_items(value: Any) -> list[ReportItem]:
    """``[{label, score, comment}]`` with scores clamped; unusable entries dropped."""
    if not isinstance(value, list):
        return []
    items: list[ReportItem] = []
    for entry in value:
        if not isinstance(entry, dict):
            continue
        label = clean_text(entry.get("label") or entry.get("name") or entry.get("question"), 120)
        comment = clean_text(entry.get("comment") or entry.get("note"))
        if not label or has_verdict_words(label):
            continue
        items.append(ReportItem(label=label, score=clamp_score(entry.get("score")),
                                comment="" if has_verdict_words(comment) else comment))
    return items[:MAX_ITEMS]


# --- integrity: always written by code (SOW-04: evidence for a human) ----------------------


def _kinds(counts: dict[str, int], lang: str) -> str:
    parts = []
    for kind, n in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])):
        if n <= 0:
            continue
        en, vi = _KIND_LABELS.get(kind, (kind.replace("_", " "), kind.replace("_", " ")))
        parts.append(f"{vi if lang == 'vi' else en} ×{n}")
    return ", ".join(parts)


def _total(integrity: IntegrityInput) -> int:
    return max(integrity.total, sum(n for n in integrity.counts.values() if n > 0))


def integrity_note(integrity: IntegrityInput, language: str | None) -> str:
    """"N moments flagged for review (kinds)" — or none — plus what could not be checked."""
    lang, total = language_of(language), _total(integrity)
    kinds = _kinds(integrity.counts, lang)
    if lang == "vi":
        note = ("Không có thời điểm nào được đánh dấu để xem lại." if total == 0 else
                f"{total} thời điểm được đánh dấu để xem lại" + (f" ({kinds})" if kinds else "")
                + ". Đây là tín hiệu để người xem lại trên video, không phải kết luận.")
        missing = "Không kiểm tra được: "
    else:
        moments = "moment" if total == 1 else "moments"
        note = ("No moments were flagged for review." if total == 0 else
                f"{total} {moments} flagged for review" + (f" ({kinds})" if kinds else "")
                + ". These are signals for a person to check on the recording, not a conclusion.")
        missing = "Not checked: "
    if integrity.unsupported:
        note += " " + missing + ", ".join(integrity.unsupported) + "."
    return note


def integrity_overview(req: RollupRequest) -> str:
    """The roll-up's integrity line: total over the phases, then per phase."""
    lang = language_of(req.language)
    totals = [(p.type, _total(p.integrity)) for p in req.phases]
    total = sum(n for _, n in totals)
    per_phase = ", ".join(
        f"{_PHASE_LABELS.get(kind, (kind, kind))[1 if lang == 'vi' else 0]} {n}"
        for kind, n in totals
    )
    if lang == "vi":
        if total == 0:
            return "Không có thời điểm nào được đánh dấu để xem lại ở các vòng."
        return (f"{total} thời điểm được đánh dấu để xem lại ({per_phase}). "
                "Đây là tín hiệu để người xem lại trên video, không phải kết luận.")
    if total == 0:
        return "No moments were flagged for review in any phase."
    moments = "moment" if total == 1 else "moments"
    return (f"{total} {moments} flagged for review across the phases ({per_phase}). "
            "These are signals for a person to check on the recordings, not a conclusion.")


# --- OA: the automatic result --------------------------------------------------------------


def oa_score(oa: dict | None) -> int | None:
    """The OA's automatic score (``result.score``, 0-100), when there is one."""
    return clamp_score(((oa or {}).get("result") or {}).get("score"))


def oa_items(oa: dict | None) -> list[ReportItem]:
    """One item per OA part from the automatic result: the quiz, then each coding task."""
    result = (oa or {}).get("result") or {}
    items: list[ReportItem] = []
    quiz = result.get("quiz") or {}
    if isinstance(quiz, dict) and quiz.get("total"):
        correct, total = int(quiz.get("correct") or 0), int(quiz["total"])
        items.append(ReportItem(label="Quiz", score=clamp_score(correct / total * 100),
                                comment=f"{correct}/{total} correct"))
    for task in result.get("coding") or []:
        if not isinstance(task, dict) or not task.get("total"):
            continue
        passed, total = int(task.get("passed") or 0), int(task["total"])
        label = clean_text(task.get("title") or task.get("task_id") or "Coding task", 120)
        items.append(ReportItem(label=label, score=clamp_score(passed / total * 100),
                                comment=f"{passed}/{total} tests passed"))
    return items[:MAX_ITEMS]


# --- the report from a model answer, or without one -----------------------------------------


def session_fallback(req: SessionReportRequest) -> SessionReportResponse:
    """The deterministic report when the model is unavailable: an OA keeps its automatic
    score; anything else is not scored."""
    score = oa_score(req.oa) if req.session_type == "oa" else None
    summary = UNAVAILABLE + "."
    if score is not None:
        summary += f" The score is the automatic OA result ({score}/100)."
    return SessionReportResponse(
        score=score, verdict_hint=verdict_for(score), summary=summary,
        items=oa_items(req.oa) if req.session_type == "oa" else [],
        integrity_note=integrity_note(req.integrity, req.language), source="fallback",
    )


def session_report(data: dict, req: SessionReportRequest) -> SessionReportResponse | None:
    """A safe report from the model's JSON; None when it holds nothing usable."""
    score = clamp_score(data.get("score"))
    verdict = normalize_verdict(data.get("verdict_hint"), score)
    if req.session_type == "oa" and oa_score(req.oa) is not None:
        # An OA is scored by its tests, not by the model (B4): the model only explains it.
        score = oa_score(req.oa)
        verdict = verdict_for(score)
    summary = clean_summary(data.get("summary"))
    items = clean_items(data.get("items"))
    if score is None and not summary and not items:
        return None
    if req.session_type == "oa" and not items:
        items = oa_items(req.oa)
    return SessionReportResponse(
        score=score, verdict_hint=verdict,
        summary=summary, strengths=clean_list(data.get("strengths")),
        concerns=clean_list(data.get("concerns")), items=items,
        integrity_note=integrity_note(req.integrity, req.language), source="ai",
    )


def rollup_fallback(req: RollupRequest) -> RollupResponse:
    """The deterministic roll-up when the model is unavailable (no recommendation: hold)."""
    return RollupResponse(summary=UNAVAILABLE + ".", recommendation="hold", risks=[],
                          integrity_overview=integrity_overview(req), source="fallback")


def rollup_report(data: dict, req: RollupRequest) -> RollupResponse | None:
    """A safe roll-up from the model's JSON; None when it holds no summary."""
    summary = clean_summary(data.get("summary"))
    if not summary:
        return None
    raw = " ".join(str(data.get("recommendation") or "").lower().replace("_", " ").split())
    return RollupResponse(
        summary=summary, recommendation=_RECOMMENDATIONS.get(raw, "hold"),
        risks=clean_list(data.get("risks")), integrity_overview=integrity_overview(req),
        source="ai",
    )
