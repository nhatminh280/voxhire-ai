"""Run the "AI suggest questions" agent on the 8 CV/JD benchmark cases and check the answers.

For every case of ``evaluation/planning_cv/cases`` the real ``suggest_questions`` runs once, with the case's own HR
questions as the ``existing`` list. The markdown file holds, per case, the position, language, level, how many JD
skills and verified CV quotes the analysis gave, the suggested questions (tag, competency, expected points) and the
automatic checks, then a summary table. The text goes to the output file only; the terminal gets the path and counts.

    python -m evaluation.suggest_questions.run [--case id] --out __document__/suggest-questions/goi-y-<date>.md

Run it from ``ai-services``; the output folder is created before the first model call. The checks are plain code
(no model judge): they are a smoke test of the prompt, not a quality score.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
import time
import unicodedata
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.agents.planning.cv_analysis import CvGrounding, plan_from_grounding
from app.agents.planning.suggest import (
    N_BEHAVIORAL,
    N_QA,
    SuggestedQuestion,
    SuggestRequest,
    suggest_questions,
)
from app.contracts import InterviewRequest, PlanContract, SeniorityLevel, SkillKind
from evaluation.planning_cv.score import _SEGMENT_SPLIT, CASES_DIR, _is_mixed_script, load_cases

AGENT = "suggest_questions"
DEFAULT_BUDGET_USD = 0.10

# Personal-data topics a screening question must not touch (English whole words / Vietnamese phrases).
PERSONAL_KEYWORDS = (
    "age", "gender", "married", "marital", "religion", "pregnant", "pregnancy", "date of birth", "birthday",
    "tuổi", "kết hôn", "lập gia đình", "gia đình", "giới tính", "tôn giáo", "mang thai", "quê quán", "năm sinh",
    "ngày sinh",
)

# Behavioral themes by keyword (English / Vietnamese); a question with none of them counts as "other".
THEMES = {
    "disagreement": ("disagree", "disagreement", "conflict", "bất đồng", "xung đột", "mâu thuẫn"),
    "mistake": ("mistake", "failure", "incident", "outage", "went wrong", "lỗi", "sai sót", "sự cố", "thất bại"),
    "deadline": ("deadline", "priorit", "tight", "trễ hạn", "hạn chót", "ưu tiên", "áp lực"),
    "learning": ("learn", "new technology", "new tool", "unfamiliar", "học", "công nghệ mới"),
    "feedback": ("feedback", "phản hồi", "góp ý"),
    "stakeholders": ("stakeholder", "non-technical", "product manager", "customer", "client", "khách hàng", "bên liên quan"),
    "ownership": ("ownership", "own ", "initiative", "took responsibility", "trách nhiệm", "chủ động"),
}
LEVEL_WORDS = ("senior", "junior", "mid-level", "entry-level", "intern", "seniority", "thâm niên", "cấp bậc")

_STOP = frozenset(
    """that this with from have your what when which where about would could should their there been were
    into over than then them they also each such more most some very using used use work worked team the and for
    của cho các một những được trong với đã này khi để""".split()
)
_WORD = re.compile(r"[^\W_]+(?:[+#.\-][^\W_]+)*[+#]*", re.UNICODE)


def _norm(text: str) -> str:
    return " ".join(unicodedata.normalize("NFC", text).casefold().split())


def has_vi_marks(text: str) -> bool:
    """True when the text has a letter with a diacritic (or đ): Vietnamese does, plain English does not."""
    return any(ch in "đĐ" or (ch.isalpha() and unicodedata.normalize("NFD", ch) != ch) for ch in text)


def language_ok(texts: list[str], lang: str) -> bool:
    """Every text matches ``lang``: Vietnamese has diacritics, English has none; no foreign script in either."""
    if not texts:
        return False
    for t in texts:
        if _is_mixed_script(t):
            return False
        if has_vi_marks(t) != (lang == "vi"):
            return False
    return True


def _contains(text: str, term: str) -> bool:
    """Whole-word, case-insensitive: ``term`` is not glued to a letter or digit on either side."""
    term = _norm(term)
    return bool(term) and re.search(rf"(?<!\w){re.escape(term)}(?!\w)", _norm(text)) is not None


def personal_hits(texts: list[str]) -> list[str]:
    """The personal-data keywords found in any of ``texts`` (whole-word match)."""
    return [k for k in PERSONAL_KEYWORDS if any(_contains(t, k) for t in texts)]


def theme_of(text: str) -> str:
    """The behavioral theme of a question by keyword; ``other`` when none matches."""
    t = _norm(text)
    return next((name for name, keys in THEMES.items() if any(k in t for k in keys)), "other")


def level_mentions(texts: list[str]) -> int:
    """How many question texts name a seniority level (the level is for depth only, never for the text)."""
    return sum(any(_contains(t, w) for w in LEVEL_WORDS) for t in texts)


def duplicates(questions: list[SuggestedQuestion], existing: list[str]) -> int:
    """How many suggested questions equal (casefold, whitespace collapsed) an existing HR question."""
    have = {" ".join(q.split()).casefold() for q in existing}
    return sum(" ".join(q.text.split()).casefold() in have for q in questions)


def _skill_terms(plan: PlanContract) -> list[str]:
    terms = []
    for s in plan.jd_skills:
        name = _norm(s.name)
        terms += [name, *(seg.strip() for seg in _SEGMENT_SPLIT.split(name))]
    terms += [_norm(e.name) for e in plan.skill_evidence]
    return sorted({t for t in terms if len(t) >= 2})


def _quote_terms(plan: PlanContract) -> list[str]:
    """Words (4+ characters, not a stop word) of the verified quotes."""
    words = set()
    for e in plan.skill_evidence:
        words |= {w for w in map(_norm, _WORD.findall(e.evidence)) if len(w) >= 4 and w not in _STOP}
    return sorted(words)


def grounded(questions: list[SuggestedQuestion], plan: PlanContract | None) -> dict[str, Any] | None:
    """How many qa questions name a JD skill or a word of a verified CV quote; ``None`` without an analysis."""
    if plan is None:
        return None
    skills, words = _skill_terms(plan), _quote_terms(plan)
    qa = [q for q in questions if q.tag == "qa"]
    by_skill = by_word = 0
    for q in qa:
        if any(_contains(q.text, t) for t in skills):
            by_skill += 1
        elif any(_contains(q.text, t) for t in words):
            by_word += 1
    return {"k": by_skill + by_word, "n": len(qa), "by_skill": by_skill, "by_word": by_word}


def expected_lang(questions: list[SuggestedQuestion], lang: str) -> dict[str, int] | None:
    """For a Vietnamese case: how many non-empty `expected` lines have a Vietnamese letter; ``None`` for English."""
    if lang != "vi":
        return None
    lines = [q.expected for q in questions if q.expected.strip()]
    return {"k": sum(has_vi_marks(x) for x in lines), "n": len(lines)}


def check_case(case: dict[str, Any], questions: list[SuggestedQuestion] | None, plan: PlanContract | None) -> dict[str, Any]:
    """The automatic checks of one case (pure; no model)."""
    qs = questions or []
    existing = [q["text"] for q in case["questions"]]
    texts = [q.text for q in qs]
    qa = sum(q.tag == "qa" for q in qs)
    beh = sum(q.tag == "behavioral" for q in qs)
    return {
        "qa": qa,
        "behavioral": beh,
        "count_ok": qa == N_QA and beh == N_BEHAVIORAL,
        "language_ok": language_ok(texts, case.get("lang", "vi")),
        "grounded": grounded(qs, plan),
        "personal": personal_hits(texts + [q.expected for q in qs]),
        "duplicates": duplicates(qs, existing),
        "expected_lang": expected_lang(qs, case.get("lang", "vi")),
        "themes": sorted({theme_of(q.text) for q in qs if q.tag == "behavioral"}),
        "level_mentions": level_mentions(texts),
    }


class Recorder:
    """Wraps a client: passes every call through and keeps the ``cv_analysis`` grounding for the report."""

    def __init__(self, client: Any):
        self._client = client
        self.grounding: CvGrounding | None = None

    def call(self, agent: str, messages: list[dict[str, Any]], result_type: type, *, interview_id: str | None = None):
        result = self._client.call(agent, messages, result_type, interview_id=interview_id)
        if isinstance(result, CvGrounding):
            self.grounding = result
        return result


def run_case(case: dict[str, Any], client: Any, spent: Callable[[], float], repeat: int = 1) -> dict[str, Any]:
    """One suggestion for ``case``; the row has the questions, plan counts, checks, seconds and cost."""
    req = SuggestRequest(
        position=case["position"],
        jd=case["jd"],
        cv=case["cv"],
        language=case.get("lang", "vi"),
        level=case["level"],
        existing=[q["text"] for q in case["questions"]],
    )
    rec = Recorder(client)
    before, start = spent(), time.monotonic()
    questions = suggest_questions(req, rec, interview_id=f"suggest-eval-{case['id']}-{repeat}")
    seconds = time.monotonic() - start
    plan = None
    if rec.grounding is not None:
        plan, _ = plan_from_grounding(
            rec.grounding,
            InterviewRequest(
                position=case["position"],
                jd=case["jd"],
                cv=case["cv"],
                level=SeniorityLevel(case["level"]),
                scheduled_at=0,
            ),
        )
    return {
        "id": case["id"],
        "repeat": repeat,
        "position": case["position"],
        "lang": case.get("lang", "vi"),
        "level": case["level"],
        "skills": len(plan.jd_skills) if plan else None,
        "verified": sum(s.kind == SkillKind.verify_cv for s in plan.jd_skills) if plan else None,
        "evidence": len(plan.skill_evidence) if plan else None,
        "existing": len(case["questions"]),
        "questions": questions or [],
        "failed": questions is None,
        "seconds": seconds,
        "cost": spent() - before,
        "checks": check_case(case, questions, plan),
    }


def _g(c: dict[str, Any]) -> str:
    g = c["grounded"]
    return "n/a" if g is None else f"{g['k']}/{g['n']}"


def _x(c: dict[str, Any]) -> str:
    x = c["expected_lang"]
    return "-" if x is None else f"{x['k']}/{x['n']}"


def _ok(flag: bool) -> str:
    return "ok" if flag else "FAIL"


def summary_line(results: list[dict[str, Any]]) -> str:
    """One line with the totals of every check."""
    cs = [r["checks"] for r in results]
    g = [c["grounded"] for c in cs if c["grounded"] is not None]
    ex = [c["expected_lang"] for c in cs if c["expected_lang"]]
    themes = [t for c in cs for t in c["themes"]]
    two = sum(len(c["themes"]) >= 2 for c in cs)
    return (
        f"runs {len(results)}; 3+2 ok {sum(c['count_ok'] for c in cs)}/{len(cs)}; "
        f"language ok {sum(c['language_ok'] for c in cs)}/{len(cs)}; "
        f"grounded qa {sum(x['k'] for x in g)}/{sum(x['n'] for x in g)} ({len(g)} cases with an analysis); "
        f"personal-data hits {sum(len(c['personal']) for c in cs)}; "
        f"duplicates of HR questions {sum(c['duplicates'] for c in cs)}; "
        f"failed cases {sum(r['failed'] for r in results)}; "
        f"expected in the session language (vi cases) {sum(x['k'] for x in ex)}/{sum(x['n'] for x in ex)}; "
        f"runs with 2 different behavioral themes {two}/{len(cs)}, themes seen {len(set(themes))}, "
        f"runs with a disagreement question {sum('disagreement' in c['themes'] for c in cs)}/{len(cs)}; "
        f"questions that mention the level {sum(c['level_mentions'] for c in cs)}"
    )


def write_report(path: Path, results: list[dict[str, Any]], *, model: str, commit: str | None) -> None:
    """The markdown file: header, summary table, then every case with its questions."""
    total_cost = sum(r["cost"] for r in results)
    lines = [
        "# AI suggest questions: run on the benchmark cases",
        "",
        f"Generated {datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC. Cases are fictional or a repo fixture; "
        "each case's own HR questions are the `existing` list.",
        f"Agent `{AGENT}`, model: {model}; code commit at run time: {commit or 'unknown'}; "
        f"cost: ${total_cost:.4f}.",
        "",
        "The checks are plain code (no model judge). Grounded = a qa question names a JD skill (whole word) or a word "
        "of 4+ letters from a verified CV quote; `n/a` when the CV analysis gave nothing. Eight cases is a smoke test, "
        "not a quality score.",
        "",
        "## Summary",
        "",
        summary_line(results),
        "",
        "| case / run | lang | level | skills / quotes | 3+2 | language | grounded qa | personal data | duplicates | expected in language | behavioral themes | level mentions | seconds | cost |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for r in results:
        c = r["checks"]
        sq = "-" if r["skills"] is None else f"{r['skills']} / {r['evidence']}"
        lines.append(
            f"| {r['id']} #{r['repeat']} | {r['lang']} | {r['level']} | {sq} | {c['qa']}+{c['behavioral']} {_ok(c['count_ok'])} "
            f"| {_ok(c['language_ok'])} | {_g(c)} | {len(c['personal'])} | {c['duplicates']} "
            f"| {_x(c)} | {', '.join(c['themes']) or '-'} | {c['level_mentions']} | {r['seconds']:.1f} "
            f"| ${r['cost']:.4f} |"
        )
    for r in results:
        c = r["checks"]
        sq = "no CV analysis" if r["skills"] is None else (
            f"{r['skills']} JD skills ({r['verified']} verified), {r['evidence']} verified CV quotes"
        )
        lines += [
            "",
            f"## {r['id']} (run {r['repeat']})",
            "",
            f"- position: {r['position']}; language: {r['lang']}; level: {r['level']}",
            f"- analysis: {sq}; HR questions already present: {r['existing']}",
            f"- checks: 3+2 {c['qa']}+{c['behavioral']} {_ok(c['count_ok'])}; language {_ok(c['language_ok'])}; "
            f"grounded qa: {_g(c)}"
            + (f" (skill name {c['grounded']['by_skill']}, quote word only {c['grounded']['by_word']})" if c["grounded"] else "")
            + f"; personal-data hits: {', '.join(c['personal']) or 'none'}; duplicates: {c['duplicates']}; "
            f"expected in language: {_x(c)}; behavioral themes: {', '.join(c['themes']) or '-'}; "
            f"level mentions: {c['level_mentions']}; "
            f"seconds: {r['seconds']:.1f}",
        ]
        if r["failed"]:
            lines += ["", "No questions came back (the agent returned None)."]
        for i, q in enumerate(r["questions"], 1):
            lines += [
                "",
                f"{i}. **{q.tag}** / {q.competency.value}: {q.text}",
                f"   - expected: {q.expected or '(none)'}",
            ]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _git_commit() -> str | None:
    """Short SHA of the checkout this file lives in; None when git cannot say."""
    try:
        out = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=Path(__file__).resolve().parent,
            capture_output=True, text=True, timeout=10, check=True,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout.strip() or None


def _live_client(budget_usd: float):
    """The real ``LlmClient`` with its own Budget; returns ``(client, spent, model)``."""
    from app.llm.budget import Budget
    from app.llm.client import LlmClient
    from app.llm.settings import load_settings
    from app.orchestrator.adapters.live.session_ports import shared_call_logger

    settings = load_settings()
    budget = Budget(budget_usd)
    return LlmClient(settings, budget, shared_call_logger()), (lambda: budget.spent_usd), settings.for_agent(AGENT).model


def main(
    argv: list[str] | None = None,
    *,
    client: Any = None,
    spent: Callable[[], float] | None = None,
    model: str | None = None,
) -> int:
    """CLI entry; returns the exit code. Prints the output path and counts only."""
    ap = argparse.ArgumentParser(prog="python -m evaluation.suggest_questions.run", description=__doc__.split("\n")[0])
    ap.add_argument("--case", help="run only this case id")
    ap.add_argument("--out", required=True, type=Path, help="markdown file to write")
    ap.add_argument("--repeats", type=int, default=1, help="runs per case")
    ap.add_argument("--budget", type=float, default=DEFAULT_BUDGET_USD, help="spending cap in USD")
    ap.add_argument("--cases-dir", type=Path, default=CASES_DIR, help=argparse.SUPPRESS)
    args = ap.parse_args(argv)

    cases = [c for c in load_cases(args.cases_dir) if args.case in (None, c["id"])]
    if not cases:
        print("error: no case matches", file=sys.stderr)
        return 2
    args.out.parent.mkdir(parents=True, exist_ok=True)  # before any paid call
    if client is None:
        client, spent, model = _live_client(args.budget)
    spent = spent or (lambda: 0.0)
    results = [run_case(case, client, spent, n) for n in range(1, args.repeats + 1) for case in cases]
    write_report(args.out, results, model=model or "unknown", commit=_git_commit())
    print(f"wrote {args.out}: {len(results)} runs, {sum(not r['failed'] for r in results)} with questions, "
          f"{sum(len(r['questions']) for r in results)} questions, cost ${sum(r['cost'] for r in results):.4f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
