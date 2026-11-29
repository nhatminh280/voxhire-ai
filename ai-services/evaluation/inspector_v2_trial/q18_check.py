"""Does the grader omit an asked question? Runs the plain 20-question AI session N times with the real SessionSheet
schema (budget cap 1 cent, log_content=False) and prints numbers only: question rows the model returned, rows kept
after validation, and the ids of asked questions with no row. Usage: q18_check.py OUT.json [N=5] ; `--dry` builds the
session and messages without a call. No key is read or printed here; the app's own LlmClient finds it."""
import json
import sys

from app.agents.inspector.domain.session_eval import PROMPT_VERSION, SessionSheet, build_contract, build_messages
from app.llm.budget import Budget
from app.llm.calllog import CallLogger
from app.llm.client import LlmClient
from app.llm.settings import load_settings

from real_trial import QA, session as ai_session


def asked_ids(ev) -> list[str]:
    return [q.id for q in ev.questions if q.asked is True and q.id]


def main() -> None:
    ev = ai_session("q18-check", QA)
    if sys.argv[1] == "--dry":
        msgs = build_messages(ev)
        print(PROMPT_VERSION, "asked", len(asked_ids(ev)), "chars", sum(len(m["content"]) for m in msgs))
        return
    out, n = sys.argv[1], int(sys.argv[2]) if len(sys.argv) > 2 else 5
    budget = Budget(0.01)  # hard cap: 1 cent
    client = LlmClient(load_settings(), budget, CallLogger(out + ".calls.jsonl", log_content=False))
    asked, results = set(asked_ids(ev)), []
    for i in range(1, n + 1):
        try:
            sheet, rec = client.call_with_record("inspector", build_messages(ev), SessionSheet, interview_id=ev.session_id)
            kept = {r.question_id for r in build_contract(ev, sheet, model=rec.model).question_scores}
            res = {"run": i, "prompt_version": PROMPT_VERSION, "asked": len(asked), "rows_returned": len(sheet.questions),
                   "rows_kept": len(kept), "missing_ids": sorted(asked - kept), "cost_usd": rec.cost_usd}
        except Exception as exc:
            res = {"run": i, "error": type(exc).__name__, "message": str(exc)[:300]}
        results.append(res)
        print(json.dumps(res, ensure_ascii=False), flush=True)
    results.append({"spent_usd": round(budget.spent_usd, 5)})
    with open(out, "w", encoding="utf-8") as f:
        json.dump(results, f, ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main()
