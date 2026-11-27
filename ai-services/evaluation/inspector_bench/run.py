"""CLI of the Inspector benchmark: ``--dry-run`` (default) or ``--run``.

Round 0: session ``be-mid`` x 1 run x every model. Round 1: all sessions x
3 runs x the models given by ``--models``. A dry run prints the cost
estimate and the cap only; it builds no client and reads no key.
"""

import argparse
from pathlib import Path

from .runner import estimate, load_models, reasoning_on, run_round
from .schema import ModelEntry
from .sessions import load_sessions

HERE = Path(__file__).parent
SESSIONS_DIR = HERE / "sessions"
MODELS_PATH = HERE / "models.toml"
OUT_ROOT = HERE / "out"

ROUND_0_SESSION = "be-mid"
ROUND_0_REPEATS = 1
ROUND_1_REPEATS = 3
DEFAULT_CAP = {0: 0.50, 1: 8.00}


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="inspector_bench.run")
    p.add_argument("--round", type=int, choices=(0, 1), required=True)
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", default=True)
    mode.add_argument("--run", action="store_true")
    p.add_argument("--models", help="comma-separated model ids to keep")
    p.add_argument("--cap", type=float, help="hard spending cap in USD")
    p.add_argument(
        "--debug",
        action="store_true",
        help="on an unexpected error, re-raise with the full traceback",
    )
    return p


def _select_models(
    all_models: list[ModelEntry], wanted: str | None, round_no: int
) -> list[ModelEntry]:
    if wanted is None:
        if round_no == 1:
            raise SystemExit("round 1 needs --models <id,id,...>")
        return all_models
    ids = [x.strip() for x in wanted.split(",") if x.strip()]
    known = {m.id: m for m in all_models}
    unknown = [i for i in ids if i not in known]
    if unknown or not ids:
        raise SystemExit(f"unknown model id(s): {', '.join(unknown) or '(none)'}")
    return [known[i] for i in ids]


def main(argv: list[str] | None = None) -> int:
    """Entry point; returns the process exit code."""
    args = _parser().parse_args(argv)
    try:
        all_models, overrides = load_models(MODELS_PATH)
        models = _select_models(all_models, args.models, args.round)
    except SystemExit as exc:
        print(exc)
        return 2
    sessions = load_sessions(SESSIONS_DIR)
    if args.round == 0:
        sessions = [s for s in sessions if s.id == ROUND_0_SESSION]
        repeats = ROUND_0_REPEATS
    else:
        repeats = ROUND_1_REPEATS
    cap = args.cap if args.cap is not None else DEFAULT_CAP[args.round]
    est = estimate(len(sessions), models, repeats, overrides)
    runs = len(sessions) * repeats * len(models)
    print(
        f"round {args.round}: {len(sessions)} sessions x {repeats} runs x "
        f"{len(models)} models = {runs} runs"
    )
    for m in models:
        if reasoning_on(m, overrides):
            print(f"{m.id}: reasoning on (worst case uses max_tokens)")
    print(f"estimate likely=${est['likely']:.4f} worst=${est['worst']:.4f}")
    print(f"cap=${cap:.2f}")
    if not args.run:
        print("dry-run: nothing was called")
        return 0
    run_round(
        args.round,
        sessions,
        models,
        repeats,
        cap,
        OUT_ROOT / f"round-{args.round}",
        overrides=overrides,
        debug=args.debug,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
