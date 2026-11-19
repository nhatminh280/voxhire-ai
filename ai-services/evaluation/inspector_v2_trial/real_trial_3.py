"""Third real Inspector v2 run (within the user's ~1 cent approval, 20/11): prompt v6 on the quan_sat session (I-1) and
the 20-question AI session ("không biết" must score 1, F2). Same output rules as real_trial_2."""
import json
import sys

from app.llm.budget import Budget
from app.llm.calllog import CallLogger
from app.llm.client import LlmClient
from app.llm.settings import load_settings

from real_trial import QA, session as ai_session
from real_trial_2 import human_session, run


def main() -> None:
    out = sys.argv[1]
    budget = Budget(0.01)  # hard cap: 1 cent
    client = LlmClient(load_settings(), budget, CallLogger(out + ".calls.jsonl", log_content=False))
    results = []
    for label, ev in (("quan_sat-10q", human_session("t3-quan-sat")), ("ai-20q", ai_session("t3-20q", QA))):
        try:
            results.append(run(client, ev, label))
        except Exception as exc:
            results.append({"run": label, "error": type(exc).__name__, "message": str(exc)[:300]})
        print(json.dumps(results[-1], ensure_ascii=False), flush=True)
    results.append({"spent_usd": round(budget.spent_usd, 5)})
    with open(out, "w", encoding="utf-8") as f:
        json.dump(results, f, ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main()
