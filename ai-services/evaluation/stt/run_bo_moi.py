"""Run the new benchmark sets (FLEURS vi, vi-asr-tech-test) through Groq: estimate the cost, then run job by job.

Usage: python run_bo_moi.py [--dry-run] [--config groq-turbo|groq-v3]
Jobs = (config, set, mode): fleurs plain, techtest plain, techtest it (fixed IT prompt), for both Groq models.
The table and TOTAL are printed before anything runs; the run aborts (exit 1) when the total of ALL 6 jobs exceeds
run_groq.COST_CAP_USD, even with --config: the cap is the budget of the whole plan, and parallel --config processes
share no spend counter. --config runs one model only (turbo and v3 can run in two parallel processes). Each job is a run_groq.py subprocess writing runs/bo-moi/<set>/<config>-<mode>.jsonl.
"""
import argparse
import json
import subprocess
import sys
from pathlib import Path

import run_groq

STT_DIR = Path(__file__).resolve().parent
SET_MODES = [("fleurs", "plain"), ("techtest", "plain"), ("techtest", "it")]
JOBS: list[tuple[str, str, str]] = [(c, s, m) for c in ("groq-turbo", "groq-v3") for s, m in SET_MODES]


def estimate_jobs(jobs: list[tuple[str, str, str]], stt_dir: Path) -> list[dict]:
    """One row per job: requests, billed seconds (10 s minimum per request) and USD at the config's list price."""
    rows = []
    for config, set_name, mode in jobs:
        manifest = [json.loads(l) for l in (stt_dir / f"manifest.{set_name}.jsonl").read_text().splitlines() if l.strip()]
        items = run_groq.build_items(manifest, stt_dir / "data", mode, None)
        billed = run_groq.billed_seconds([it["duration_s"] for it in items])
        rows.append({"job": f"{config}/{set_name}/{mode}", "requests": len(items), "billed_s": billed,
                     "usd": run_groq.cost_usd(billed, run_groq.CONFIGS[config][1])})
    return rows


def total_usd(rows: list[dict]) -> float:
    return sum(r["usd"] for r in rows)


def _print_table(rows: list[dict]) -> None:
    print(f"{'job':<30}{'requests':>9}{'billed s':>10}{'USD':>10}")
    for r in rows:
        print(f"{r['job']:<30}{r['requests']:>9}{r['billed_s']:>10.0f}{r['usd']:>10.4f}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--config", choices=sorted(run_groq.CONFIGS), default=None)
    args = ap.parse_args(argv)

    jobs = [j for j in JOBS if args.config in (None, j[0])]
    all_rows = estimate_jobs(JOBS, STT_DIR)
    rows = [r for r, j in zip(all_rows, JOBS) if j in jobs]
    _print_table(rows)
    total = total_usd(rows)
    full_total = total_usd(all_rows)
    print(f"TOTAL (selected) ${total:.4f}")
    print(f"TOTAL (all {len(JOBS)} jobs) ${full_total:.4f} (cap ${run_groq.COST_CAP_USD})")
    if full_total > run_groq.COST_CAP_USD:  # cap = whole-plan budget, not per process
        print("estimate above the cap, aborting")
        return 1
    if args.dry_run:
        return 0

    for config, set_name, mode in jobs:
        cmd = [sys.executable, "run_groq.py", "--config", config, "--mode", mode,
               "--manifest", f"manifest.{set_name}.jsonl", "--data", "data", "--out", f"runs/bo-moi/{set_name}"]
        print(f"running {config}/{set_name}/{mode}", flush=True)
        rc = subprocess.run(cmd, cwd=STT_DIR, check=False).returncode
        if rc != 0:
            print(f"job {config}/{set_name}/{mode} exited with {rc}, stopping")
            return rc
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
