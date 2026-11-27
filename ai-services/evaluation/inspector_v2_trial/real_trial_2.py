"""Second real Inspector v2 run (user-approved 20/11, ~1 cent): the session types the first run did not cover, plus a
stability check. Synthetic sessions only. Prints counts, timings, tokens, cost and scores; per-question rationale is NOT
printed. No key is read or printed here; the app's own LlmClient finds it."""

import json
import sys
import time

from app.contracts.evidence import (
    EvidenceCoding, EvidenceJob, EvidenceJudge, EvidenceJudgeGroup, EvidenceQuestion, EvidenceQuiz, EvidenceQuizItem,
    EvidenceTurn, SessionEvidence,
)
from app.agents.inspector.domain.session_eval import PROMPT_VERSION, SessionSheet, build_contract, build_messages
from app.llm.budget import Budget
from app.llm.calllog import CallLogger
from app.llm.client import LlmClient
from app.llm.settings import load_settings

from real_trial import EXTRA, JD, QA, WEIGHTS, session as ai_session

EN_QA = [
    ("technical_depth", "How does an index speed up a query in PostgreSQL?",
     "A B-tree index keeps the keys sorted, so a lookup is logarithmic instead of a full scan. The cost is slower "
     "writes, so I only index columns we filter or join on.", "good"),
    ("technical_depth", "What is the default isolation level in PostgreSQL?", "I'm not sure, I don't know.", "dunno"),
    ("problem_solving", "An endpoint takes three seconds. How do you find the cause?",
     "I measure first with tracing to see whether the time is in the database, an external call or our code, then "
     "fix the biggest part and measure again.", "good"),
    ("problem_solving", "How would you stop a background job from running twice?", "Maybe add a retry.", "mid"),
    ("domain_knowledge", "What matters most in a payment system?",
     "Never charging twice, so every payment needs an idempotency key, plus daily reconciliation with the bank.", "good"),
    ("communication", "Explain REST to someone who is not technical.",
     "It is like ordering in a restaurant: each URL is a dish, and GET or POST says whether you read the menu or "
     "place an order.", "good"),
    ("collaboration", "Tell me about a disagreement with a colleague.",
     "We disagreed on API naming, I wrote both options down, our lead picked my colleague's, and since then we agree "
     "conventions first.", "good"),
    ("collaboration", "Do you prefer working alone or in a team?", "Team, I guess.", "mid"),
]

HUMAN_QA = QA[:10]  # a human interviewer asks the first ten questions


def human_session(sid: str) -> SessionEvidence:
    """quan_sat: an HR interviewer runs the conversation; nothing records which planned question they put (asked None)."""
    turns, t = [], 0.0

    def say(speaker: str, text: str, name: str | None = None) -> None:
        nonlocal t
        turns.append(EvidenceTurn(turn=len(turns), speaker=speaker, name=name, text=text, start_s=t, end_s=t + 8,
                                  section="qa"))
        t += 10

    say("interviewer", "Chào em, chị là Lan bên nhân sự, mình bắt đầu nhé.", "Lan")
    for _, q, a, kind in HUMAN_QA:
        say("interviewer", q.replace("bạn", "em").replace("Bạn", "Em"), "Lan")
        if kind == "repeat":
            say("candidate", "Dạ... em...")
            say("interviewer", "Chị hỏi lại nhé: " + q, "Lan")
        say("candidate", a)
    say("interviewer", "Cảm ơn em, chị sẽ báo kết quả sau.", "Lan")
    questions = [EvidenceQuestion(id=f"q{i}", text=q, competency=c, source="hr", asked=None)
                 for i, (c, q, _, _) in enumerate(QA[:15], 1)]
    return SessionEvidence(
        evidence_version=1, session_id=sid, application_id="app-trial", session_type="screening", mode="quan_sat",
        language="vi", job=EvidenceJob(position="Backend Developer", level="mid", jd_text=JD), weights=WEIGHTS,
        t0=0.0, ended_at=t, complete=True, end_reason="completed", transcript=turns, questions=questions,
    )


def early_end(sid: str) -> SessionEvidence:
    """AI screening that ended after 6 of 20 questions (candidate left): the other 14 were never asked."""
    full = ai_session(sid, QA[:6])
    rest = [EvidenceQuestion(id=f"q{i}", text=q, competency=c, source="hr", asked=False)
            for i, (c, q, _, _) in enumerate(QA[6:], 7)]
    return full.model_copy(update={"complete": False, "end_reason": "candidate_left", "questions": full.questions + rest})


def english(sid: str) -> SessionEvidence:
    ev = ai_session(sid, EN_QA)
    return ev.model_copy(update={"language": "en", "job": EvidenceJob(
        position="Backend Developer", level="mid",
        jd_text="Mid-level Python backend developer for a booking and payments platform (FastAPI, PostgreSQL).")})


CODE_P1 = '''def two_sum(nums, target):
    seen = {}
    for i, x in enumerate(nums):
        if target - x in seen:
            return [seen[target - x], i]
        seen[x] = i
    return []
'''


def oa_session(sid: str) -> SessionEvidence:
    items = [EvidenceQuizItem(id=f"k{i}", version=1, skill="python", choice="a", correct=i < 6) for i in range(10)]
    return SessionEvidence(
        evidence_version=1, session_id=sid, application_id="app-trial", session_type="oa", language="vi",
        job=EvidenceJob(position="Backend Developer", level="mid", jd_text=JD), t0=0.0, ended_at=3600.0,
        quiz=EvidenceQuiz(correct=6, total=10, items=items),
        coding=[
            EvidenceCoding(problem_id="p1", version=1, title="Two sum", language="python", final_code=CODE_P1,
                           closed_reason="submitted",
                           judge=EvidenceJudge(status="ok", score=80, judge_version="1.0.0", groups={
                               "sample": EvidenceJudgeGroup(passed=3, total=3),
                               "edge": EvidenceJudgeGroup(passed=4, total=5)})),
            EvidenceCoding(problem_id="p2", version=1, title="LRU cache", language="python",
                           final_code="class LRU:\n    pass  # TODO\n", closed_reason="time_up",
                           judge=EvidenceJudge(status="judge_error", judge_version="1.0.0")),
        ],
    )


def run(client: LlmClient, ev: SessionEvidence, label: str) -> dict:
    start = time.monotonic()
    sheet, rec = client.call_with_record("inspector", build_messages(ev), SessionSheet, interview_id=ev.session_id)
    wall = time.monotonic() - start
    contract = build_contract(ev, sheet, model=rec.model)
    sc = contract.scorecard
    cand = [x.text for x in ev.transcript if x.speaker == "candidate"]
    qs = contract.question_scores
    return {
        "run": label, "session_type": ev.session_type, "mode": ev.mode, "language": ev.language,
        "complete": ev.complete, "prompt_version": PROMPT_VERSION, "wall_s": round(wall, 1),
        "input_tokens": rec.input_tokens, "output_tokens": rec.output_tokens, "cost_usd": rec.cost_usd,
        "columns": {c.name: (c.score, c.assessed) for c in sc.competencies},
        "column_quotes_kept": sum(1 for c in sc.competencies if c.evidence),
        "column_quotes_raw": sum(1 for c in sheet.columns if c.evidence),
        "column_quotes_raw_verbatim": sum(1 for c in sheet.columns if c.evidence and any(c.evidence in t for t in cand)),
        "question_scores": [(q.question_id, q.score) for q in qs],
        "question_quotes_raw": sum(1 for q in sheet.questions if q.evidence),
        "red_flags": len(sc.red_flags), "headline_chars": len(sheet.headline or ""),
        "summary_chars": len(sheet.summary or ""), "code_review_chars": len(sheet.code_review or ""),
        "summary_lang_hint": "vi" if any(ch in (sheet.summary or "") for ch in "ăâđêôơư") else "en/other",
    }


def main() -> None:
    out = sys.argv[1]
    settings = load_settings()
    budget = Budget(0.03)  # hard cap: 3 cents
    client = LlmClient(settings, budget, CallLogger(out + ".calls.jsonl", log_content=False))
    plan = [
        ("quan_sat-10q", human_session("t2-quan-sat")),
        ("oa", oa_session("t2-oa")),
        ("english-8q", english("t2-en")),
        ("early-end-6of20", early_end("t2-early")),
        ("stability-20q-a", ai_session("t2-stab", QA)),
        ("stability-20q-b", ai_session("t2-stab", QA)),
        ("stability-20q-c", ai_session("t2-stab", QA)),
    ]
    results = []
    for label, ev in plan:
        try:
            results.append(run(client, ev, label))
        except Exception as exc:  # class and a short message only
            results.append({"run": label, "error": type(exc).__name__, "message": str(exc)[:300]})
        print(json.dumps(results[-1], ensure_ascii=False), flush=True)
    results.append({"spent_usd": round(budget.spent_usd, 5)})
    with open(out, "w", encoding="utf-8") as f:
        json.dump(results, f, ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main()
