"""Dump the numbers of one interview's orchestrator checkpoint (no candidate or agent words).

Runs INSIDE the orchestrator container (it needs ORCHESTRATOR_DSN and the langgraph saver):

    docker compose exec -T orchestrator python - <interview_id> < checkpoint_dump.py

Prints one JSON object: final state, end reason, the question log without text (move, trigger,
main_index, phase, ts, final_source, note) and the transcript turns as role, ts, chars, words and whether the turn is the closing thanks.
The DSN is read from the environment and never printed.
"""
import json
import os
import sys

import psycopg
from langgraph.checkpoint.postgres import PostgresSaver
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool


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
        }
    finally:
        pool.close()


if __name__ == "__main__":
    print(json.dumps(main(sys.argv[1]), ensure_ascii=False))
