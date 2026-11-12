"""Dump the numbers of one interview's orchestrator checkpoint (no candidate or agent words).

Runs INSIDE the orchestrator container (it needs ORCHESTRATOR_DSN and the langgraph saver):

    docker compose exec -T orchestrator python - <interview_id> < checkpoint_dump.py

Prints one JSON object: final state, end reason, the question log without text (move, trigger,
main_index, phase, ts, final_source, note) and the transcript turns as role, ts, chars, words and whether the turn is the closing thanks.
With the ASR fix on it also holds ``asr_log``: per candidate turn the raw STT text (``segments[].raw``), which the
leak check needs to look for in the logs. That is candidate text: it goes into the evidence file (out/, not
committed) and is never printed or reported. Without an ``asr_log`` the key is an empty list.
The DSN is read from the environment and never printed.
"""
import json
import os
import sys

import psycopg
from langgraph.checkpoint.postgres import PostgresSaver
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool


def asr_log_rows(ctx: dict) -> list[dict]:
    """The ctx's ``asr_log`` cut down to what the leak check reads: turn_index, ts and each segment's raw text."""
    return [{"turn_index": e.get("turn_index"), "ts": e.get("ts"),
             "segments": [{"raw": s.get("raw") or ""} for s in e.get("segments") or []]}
            for e in ctx.get("asr_log") or []]


def main(interview_id: str) -> dict:
    dsn = os.environ["ORCHESTRATOR_DSN"]
    pool = ConnectionPool(dsn, open=True, kwargs={
        "autocommit": True, "prepare_threshold": 0, "row_factory": dict_row,
        "options": "-c search_path=orchestrator"})
    try:
        saver = PostgresSaver(pool)
        tup = saver.get_tuple({"configurable": {"thread_id": interview_id}})
        if tup is None:
            return {"error": "no checkpoint"}
        ctx = tup.checkpoint["channel_values"]["ctx"]
        turns = (ctx.get("transcript") or {}).get("turns") or []
        return {
            "state": ctx.get("state"),
            "end_reason": ctx.get("end_reason"),
            "question_log": [
                {k: q.get(k) for k in ("phase", "turn_index", "ts", "trigger", "move", "main_index",
                                       "source", "final_source", "note")}
                | {"chars": len(q.get("text") or "")}
                for q in ctx.get("question_log") or []],
            "turns": [{"role": t.get("role"), "ts": t.get("ts"), "phase": t.get("phase"),
                       "chars": len(t.get("content") or ""), "words": len((t.get("content") or "").split()),
                       "thanks": (t.get("content") or "").startswith("Cảm ơn bạn đã tham gia")}
                      for t in turns],
            "asr_log": asr_log_rows(ctx),
        }
    finally:
        pool.close()


if __name__ == "__main__":
    print(json.dumps(main(sys.argv[1]), ensure_ascii=False))
