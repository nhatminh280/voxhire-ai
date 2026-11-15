"""Summarise a finished round: ``python -m evaluation.inspector_bench.summarize``.

Reads ``out/round-N/runs.jsonl`` and writes
``__document__/inspector-benchmark/ket-qua-vong-N.md``. No LLM call.
"""

import argparse
import subprocess
from pathlib import Path

from .metrics import compute_metrics, rank
from .report import write_report
from .run import MODELS_PATH, OUT_ROOT, SESSIONS_DIR
from .runner import load_models
from .schema import RunRecord
from .sessions import load_sessions

ROOT = Path(__file__).parents[2]
REPORT_DIR = ROOT / "__document__" / "inspector-benchmark"


def _head() -> str:
    try:
        out = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=True,
        )
        return out.stdout.strip() or "unknown"
    except (OSError, subprocess.CalledProcessError):
        return "unknown"


def main(argv: list[str] | None = None) -> int:
    """Entry point; returns the process exit code."""
    p = argparse.ArgumentParser(prog="inspector_bench.summarize")
    p.add_argument("--round", type=int, required=True)
    args = p.parse_args(argv)
    runs_path = OUT_ROOT / f"round-{args.round}" / "runs.jsonl"
    if not runs_path.is_file():
        print(f"no runs file for round {args.round}: {runs_path}")
        return 2
    records = [
        RunRecord.model_validate_json(line)
        for line in runs_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    sessions = load_sessions(SESSIONS_DIR)
    models, overrides = load_models(MODELS_PATH)
    metrics = compute_metrics(records, sessions, models)
    ranked, notes = rank(metrics)
    seen = {m.model_id for m in metrics}
    path = REPORT_DIR / f"ket-qua-vong-{args.round}.md"
    write_report(
        path,
        args.round,
        _head(),
        [m for m in models if m.id in seen],
        overrides,
        ranked,
        notes,
        sum(r.cost_usd for r in records),
    )
    print(f"wrote {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
