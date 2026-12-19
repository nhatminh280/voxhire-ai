"""Time and cost of one ranking at a given batch size.

    python -m evaluation.xep_hang.scale --sizes 30,100 --out scale.jsonl [--env-file PATH] [--budget 1.0]

The candidates of the labelled batches are cycled (new ids, same CVs) until the batch has the wanted size, so the
quality is not read from this run: it measures seconds, dollars, the flags and whether the order is the same when the
request is shuffled. One run per size; rows hold numbers and ids only.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import time
from pathlib import Path

from dotenv import dotenv_values

from app.agents.bridge.rank import _Guard
from app.agents.ranking.models import RankRequest
from app.agents.ranking.service import RankingUnavailable, rank_candidates
from app.llm.budget import Budget
from app.llm.calllog import CallLogger
from app.llm.client import LlmClient
from app.llm.settings import load_settings
from evaluation.xep_hang import adapter


def build(size: int) -> RankRequest:
    """``size`` candidates cycled from b1 (one JD, so the batch is one position)."""
    base = adapter.to_request(adapter.load_batch("b1"), school=False)
    cands = []
    for i in range(size):
        c = base.candidates[i % len(base.candidates)]
        cands.append(c.model_copy(update={"candidate_id": f"s{i:03d}"}))
    return base.model_copy(update={"candidates": cands})


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--sizes", default="30,100")
    ap.add_argument("--out", required=True)
    ap.add_argument("--log", default="scale.calls.log")
    ap.add_argument("--env-file", default=None)
    ap.add_argument("--budget", type=float, default=1.0)
    ap.add_argument("--deadline", type=float, default=150.0, help="seconds, as RANK_DEADLINE_S of the route")
    ap.add_argument("--shuffle-check", action="store_true", help="rank a shuffled copy too and compare the orders")
    a = ap.parse_args(argv)
    env = None
    if a.env_file:
        env = {**os.environ, **{k: v for k, v in dotenv_values(a.env_file).items() if v}}
    budget = Budget(a.budget)
    client = LlmClient(load_settings(), budget, CallLogger(a.log, False, 50_000_000, 0), env=env)
    out = Path(a.out)
    if out.exists():
        print(f"{out} exists; delete it deliberately to run again")
        return 2
    with out.open("w") as f:
        for size in (int(x) for x in a.sizes.split(",")):
            req = build(size)
            before, t = budget.spent_usd, time.time()
            row: dict = {"size": size}
            try:
                guarded = _Guard(client, time.monotonic() + a.deadline)  # what the route does
                resp = rank_candidates(req, guarded, run_id=f"scale{size}")
                row["seconds"] = round(time.time() - t, 1)
                row["usd"] = round(budget.spent_usd - before, 4)
                row["flags"] = sorted({fl for r in resp.ranking for fl in r.flags})
                row["order"] = [r.candidate_id for r in resp.ranking]
                if a.shuffle_check:
                    shuffled = list(req.candidates)
                    random.Random(size).shuffle(shuffled)
                    again = rank_candidates(req.model_copy(update={"candidates": shuffled}),
                                            _Guard(client, time.monotonic() + a.deadline), run_id=f"scale{size}b")
                    same = [r.candidate_id for r in again.ranking] == row["order"]
                    row["same_order_after_shuffle"] = same
            except RankingUnavailable:
                row["error"] = "RankingUnavailable"
            except Exception as exc:  # noqa: BLE001
                row["error"] = type(exc).__name__
            f.write(json.dumps(row) + "\n")
            f.flush()
            print({k: v for k, v in row.items() if k != "order"}, flush=True)
    print(f"total ${budget.spent_usd:.4f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
