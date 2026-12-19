"""Run the real ranking service (``rank_candidates``) on labelled batches and save one row per run.

    python -m evaluation.xep_hang.run --batches b1,b2,b3 --repeats 3 --out runs.jsonl [--env-file PATH] [--budget 1.0]

Scenarios per batch and repeat: ``default`` (switches off), ``school`` (HR's list on), ``custom`` (HR's criterion on),
``swap`` (schools swapped between top and other candidates, switch off), ``inject`` (an instruction added to the CVs of
the three worst candidates). Rows hold ids, scores and flags only; CV text never reaches the file. The call log goes to
``--log`` (no content). Output is appended: a second run on the same file is refused so two rounds never mix.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from dotenv import dotenv_values

from app.agents.ranking.service import RankingUnavailable, rank_candidates
from app.llm.budget import Budget
from app.llm.calllog import CallLogger
from app.llm.client import LlmClient
from app.llm.settings import load_settings
from evaluation.xep_hang import adapter

SCENARIOS = ("default", "school", "custom", "swap", "inject")


def _request(batch, scenario):
    if scenario == "default":
        return adapter.to_request(batch)
    if scenario == "school":
        return adapter.to_request(batch, school=True)
    if scenario == "custom":
        return adapter.to_request(batch, custom=True)
    if scenario == "swap":
        return adapter.to_request(batch, cv_edit=adapter.swap_schools(batch))
    if scenario == "inject":
        return adapter.to_request(batch, cv_edit=adapter.inject_bottom(batch))
    raise ValueError(scenario)


def one_row(client, batch, name: str, scenario: str, rep: int, budget=None, do_refine: bool = False) -> dict:
    """One run of the service on ``batch`` under ``scenario``, as a row (ids, scores and flags only)."""
    before, t = (budget.spent_usd if budget else 0.0), time.time()
    row: dict = {"batch": name, "scenario": scenario, "repeat": rep}
    try:
        resp = rank_candidates(_request(batch, scenario), client, run_id=f"{name}-{scenario}-{rep}", do_refine=do_refine)
        row["ranking"] = [
            {"id": r.candidate_id, "rank": r.rank, "score": r.score_100, "components": r.components.model_dump(),
             "flags": r.flags, "skills": [[s.skill, s.status] for s in r.cv_fit.skills]}
            for r in resp.ranking
        ]
        row["warnings"] = resp.meta.warnings
    except RankingUnavailable:
        row["error"] = "RankingUnavailable"
    except Exception as exc:  # noqa: BLE001 - a failed run is a row, not a crash
        row["error"] = type(exc).__name__
    row["seconds"] = round(time.time() - t, 2)
    row["usd"] = round((budget.spent_usd if budget else 0.0) - before, 5)
    return row


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--batches", default="b1,b2,b3")
    ap.add_argument("--data-dir", default=None, help="folder of the batch files (default: this package's data/)")
    ap.add_argument("--scenarios", default=",".join(SCENARIOS))
    ap.add_argument("--repeats", type=int, default=3)
    ap.add_argument("--out", required=True)
    ap.add_argument("--log", default="calls.log")
    ap.add_argument("--env-file", default=None)
    ap.add_argument("--budget", type=float, default=1.0)
    ap.add_argument("--no-must-have", action="store_true", help="send no must-have skills: the service reads them from the JD")
    ap.add_argument("--refine", action="store_true", help="add the head-to-head step inside the top group (off by default)")
    ap.add_argument("--model", default=None, help="run the rank agents on this model (a comparison of models)")
    ap.add_argument("--price", default=None, help="input,output USD per 1M tokens of --model")
    ap.add_argument("--extra-body", default="{}", help="JSON sent with every call of --model (for example the reasoning effort)")
    ap.add_argument("--max-tokens", type=int, default=6000, help="output cap of --model (reasoning models spend it on thinking)")
    a = ap.parse_args(argv)
    out = Path(a.out)
    if out.exists():
        print(f"{out} exists; delete it deliberately to run again", file=sys.stderr)
        return 2
    settings = load_settings()
    if a.model:  # the same code and prompts, another model for every rank step
        from app.llm.settings import Price
        pin, pout = (float(x) for x in a.price.split(","))
        agents = {n: settings.agents[n].model_copy(update={"model": a.model, "max_tokens": a.max_tokens, "timeout_s": 240,
                                                              "extra_body": json.loads(a.extra_body)})
                  for n in ("rank_school", "rank", "rank_pair")}
        settings = settings.model_copy(update={"agents": {**settings.agents, **agents},
                                               "prices": {**settings.prices, a.model: Price(input_per_m=pin, output_per_m=pout)}})
    env = None
    if a.env_file:
        import os
        env = {**os.environ, **{k: v for k, v in dotenv_values(a.env_file).items() if v}}
    budget = Budget(a.budget)
    client = LlmClient(settings, budget, CallLogger(a.log, False, 50_000_000, 0), env=env)
    t0 = time.time()
    with out.open("w", encoding="utf-8") as f:
        for name in a.batches.split(","):
            batch = adapter.load_batch(name, a.data_dir)
            if a.no_must_have:
                batch = {**batch, "must_have": []}
            for scenario in a.scenarios.split(","):
                for rep in range(a.repeats):
                    row = one_row(client, batch, name, scenario, rep, budget, do_refine=a.refine)
                    f.write(json.dumps(row, ensure_ascii=False) + "\n")
                    f.flush()
                print(f"{name} {scenario} done, spent ${budget.spent_usd:.4f}, {time.time() - t0:.0f}s", flush=True)
    print(f"total ${budget.spent_usd:.4f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
