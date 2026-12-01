"""Scoring of the CV-analysis benchmark: pure functions, no network, no models.

A case carries the CV, the JD and an answer key written by hand before any model
ran. ``score_case`` compares one model answer (a ``CvGrounding``) to the key;
``summarize`` folds the rows of a run into one line of numbers per model.
"""

from __future__ import annotations

import json
import math
import unicodedata
from collections import defaultdict
from pathlib import Path
from typing import Any

from app.agents.planning.cv_analysis import CvGrounding, quote_in_cv

CASES_DIR = Path(__file__).resolve().parent / "cases"

# Error class names that mean "the model answered but not with usable JSON".
JSON_ERRORS = frozenset({"LlmOutputError"})


def load_cases(directory: Path = CASES_DIR) -> list[dict[str, Any]]:
    """Every ``*.json`` case in ``directory``, sorted by file name."""
    return [
        json.loads(p.read_text(encoding="utf-8"))
        for p in sorted(Path(directory).glob("*.json"))
    ]


def skill_matches(name: str, item: dict[str, Any]) -> bool:
    """True when ``name`` equals the key item's skill or one alias (casefold)."""
    given = name.strip().casefold()
    return any(
        given == s.strip().casefold() for s in [item["skill"], *item["aliases"]]
    )


def _is_mixed_script(quote: str) -> bool:
    """True when a letter is neither Latin nor a combining mark.

    Latin (with the Vietnamese accents), digits, punctuation, symbols and spaces
    are fine; any other script (CJK, Cyrillic, Thai...) flags the quote.
    """
    for ch in quote:
        if ch.isalpha() and not unicodedata.name(ch, "").startswith("LATIN"):
            return True
    return False


def score_case(case: dict[str, Any], g: CvGrounding) -> dict[str, int]:
    """Score one model answer against the case's answer key.

    - an ``evidenced`` key skill is correct when an evidence entry matching it
      carries a quote really found in the CV;
    - a ``gaps`` key skill is correct when ``skill_gaps`` names it and no evidence
      entry matches it (a quote, real or not, would claim the CV backs it);
    - ``false_evidence`` counts gap skills the model gave evidence for.
    """
    cv = case["cv"]
    real = [e for e in g.skills_evidence if quote_in_cv(e.evidence, cv)]
    correct = false_evidence = 0
    for item in case["key"]["evidenced"]:
        if any(skill_matches(e.name, item) for e in real):
            correct += 1
    for item in case["key"]["gaps"]:
        claimed = any(skill_matches(e.name, item) for e in g.skills_evidence)
        listed = any(skill_matches(s, item) for s in g.skill_gaps)
        false_evidence += claimed
        correct += listed and not claimed
    quotes = [e.evidence for e in g.skills_evidence]
    return {
        "key_items": len(case["key"]["evidenced"]) + len(case["key"]["gaps"]),
        "correct": correct,
        "false_evidence": false_evidence,
        "quotes": len(quotes),
        "invented_quotes": len(g.skills_evidence) - len(real),
        "mixed_script_quotes": sum(_is_mixed_script(q) for q in quotes),
    }


def _percentile(values: list[float], p: int) -> float | None:
    """Nearest-rank percentile: sorted[ceil(p/100 * n) - 1]; None when empty."""
    if not values:
        return None
    ordered = sorted(values)
    return ordered[math.ceil(p * len(ordered) / 100) - 1]


def _ratio(num: int, den: int) -> float:
    return num / den if den else 0.0


def summarize(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """One summary per model from the rows of a run.

    A row is ``{"model", "case", "repeat", "seconds", "cost_usd", "score",
    "error"}``: ``score`` is None and ``error`` is an exception class name when
    the call failed. Accuracy and the rates use the scored rows; latency uses
    successful calls only; cost sums every call that was charged.
    """
    by_model: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        by_model[r["model"]].append(r)
    out: dict[str, dict[str, Any]] = {}
    for model, rs in by_model.items():
        scored = [r["score"] for r in rs if r["error"] is None and r["score"]]
        times = [r["seconds"] for r in rs if r["error"] is None]
        failed = [r["error"] for r in rs if r["error"] is not None]
        total = lambda key: sum(s[key] for s in scored)  # noqa: E731
        cost = sum(r["cost_usd"] or 0.0 for r in rs)
        out[model] = {
            "calls": len(rs),
            "ok": len(scored),
            "accuracy": _ratio(total("correct"), total("key_items")),
            "false_evidence": total("false_evidence"),
            "invented_rate": _ratio(total("invented_quotes"), total("quotes")),
            "mixed_rate": _ratio(total("mixed_script_quotes"), total("quotes")),
            "p50_s": _percentile(times, 50),
            "p90_s": _percentile(times, 90),
            "json_failures": sum(e in JSON_ERRORS for e in failed),
            "errors": sum(e not in JSON_ERRORS for e in failed),
            "cost_usd": cost,
            "cost_per_call_usd": cost / len(rs),
        }
    return out
