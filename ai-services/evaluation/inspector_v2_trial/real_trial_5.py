"""Fifth real Inspector v2 run (user-approved 29/11, hard cap 2 cents): prompt v9, closing turns are context only.
(a) the old 20-question AI session, to compare with v8; (b) the same session plus a closing part where the candidate
asks about salary and remote work. Checks: no quote comes from a closing turn, columns equal (a), no red flag.
No key is read or printed here; the app's own LlmClient finds it. Same output rules as real_trial_2."""
import json
import sys

from app.contracts.evidence import EvidenceTurn
from app.agents.inspector.domain.session_eval import SessionSheet, build_contract, build_messages
from app.llm.budget import Budget
from app.llm.calllog import CallLogger
from app.llm.client import LlmClient
from app.llm.settings import load_settings

from real_trial import QA, session as ai_session
from real_trial_2 import run

CLOSING = [
    ("agent", "Bạn có câu hỏi nào dành cho công ty không?"),
    ("candidate", "Lương vị trí này khoảng bao nhiêu ạ?"),
    ("agent", "Mức lương sẽ được HR trao đổi riêng với bạn ở bước sau."),
    ("candidate", "Công ty có cho làm remote không, em không thích lên văn phòng."),
    ("agent", "Phần này HR sẽ giải đáp chi tiết hơn."),
]


def with_closing(sid: str):
    """The 20-question session with the closing part inserted before the farewell turn."""
    ev = ai_session(sid, QA)
    farewell = ev.transcript[-1]
    turns, t = list(ev.transcript[:-1]), farewell.start_s
    for speaker, text in CLOSING:
        turns.append(EvidenceTurn(turn=len(turns), speaker=speaker, text=text, start_s=t, end_s=t + 8, section="closing"))
        t += 10
    turns.append(farewell.model_copy(update={"turn": len(turns), "start_s": t, "end_s": t + 8}))
    return ev.model_copy(update={"transcript": turns, "ended_at": t + 8})


def closing_quotes(client_sheet: SessionSheet, ev) -> int:
    """Quotes (columns and questions) that sit inside a closing candidate turn."""
    closing = [x.text for x in ev.transcript if x.speaker == "candidate" and x.section == "closing"]
    quotes = [c.evidence for c in client_sheet.columns if c.evidence] + [q.evidence for q in client_sheet.questions if q.evidence]
    return sum(1 for q in quotes if any(q in t or t in q for t in closing))


def main() -> None:
    out = sys.argv[1]
    budget = Budget(0.02)  # hard cap: 2 cents
    client = LlmClient(load_settings(), budget, CallLogger(out + ".calls.jsonl", log_content=False))
    results = []
    for label, ev in (("ai-20q", ai_session("t5-20q", QA)), ("ai-20q+closing", with_closing("t5-closing"))):
        try:
            sheets = []
            orig = client.call_with_record

            def spy(*a, **kw):
                sheet, rec = orig(*a, **kw)
                sheets.append(sheet)
                return sheet, rec

            client.call_with_record = spy
            try:
                res = run(client, ev, label)
            finally:
                client.call_with_record = orig
            res["closing_turns"] = sum(1 for x in ev.transcript if x.section == "closing")
            res["quotes_from_closing"] = closing_quotes(sheets[0], ev)
            results.append(res)
        except Exception as exc:
            results.append({"run": label, "error": type(exc).__name__, "message": str(exc)[:300]})
        print(json.dumps(results[-1], ensure_ascii=False), flush=True)
    results.append({"spent_usd": round(budget.spent_usd, 5)})
    with open(out, "w", encoding="utf-8") as f:
        json.dump(results, f, ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main()
