"""Summarise a finished round: ``python -m evaluation.inspector_bench.summarize``.

Reads ``out/round-N/runs.jsonl`` and writes
``__document__/inspector-benchmark/ket-qua-vong-N.md``. No LLM call.
"""

import argparse
import json
from pathlib import Path

from .metrics import compute_metrics, rank
from .report import write_report
from .run import MODELS_PATH, OUT_ROOT, SESSIONS_DIR
from .runner import git_head, load_models
from .schema import RunRecord
from .sessions import load_sessions

REPORT_DIR = Path(__file__).parents[2] / "__document__" / "inspector-benchmark"


def _head() -> str:
    return git_head()


def dedupe(records: list[RunRecord]) -> tuple[list[RunRecord], int]:
    """Keep the last record per (session, model, run); count the dropped."""
    latest: dict[tuple[str, str, int], RunRecord] = {}
    for r in records:
        latest[(r.session_id, r.model_id, r.run_idx)] = r
    return list(latest.values()), len(records) - len(latest)


def _read_meta(path: Path) -> list[dict]:
    """Entries of ``meta.json`` that look right; [] when absent or broken."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(raw, list):
        return []
    return [e for e in raw if isinstance(e, dict) and e.get("head")]


def _measurement_head(
    meta: list[dict], current: str
) -> tuple[str, bool, list[str]]:
    """(head to print, dirty, notes) from the HEADs recorded at run time."""
    if not meta:
        return (
            current,
            False,
            [
                "không có meta.json: HEAD ghi ở trên là HEAD hiện tại, có thể "
                "khác HEAD lúc đo."
            ],
        )
    heads = list(dict.fromkeys(str(e["head"]) for e in meta))
    dirty = any(e.get("dirty") for e in meta)
    notes = []
    if len(heads) > 1:
        notes.append(
            f"vòng này chạy ở nhiều HEAD khác nhau ({', '.join(heads)}): "
            "số liệu trộn nhiều bản Inspector, nên chạy lại."
        )
    elif heads[0] != current:
        notes.append(
            f"HEAD hiện tại {current} khác HEAD lúc đo {heads[0]}."
        )
    if dirty:
        notes.append(
            "lúc đo có thay đổi chưa commit ở app/ hoặc evaluation/"
            "inspector_bench: HEAD không mô tả đúng mã đã chạy."
        )
    return ", ".join(heads), dirty, notes


def main(argv: list[str] | None = None) -> int:
    """Entry point; returns the process exit code."""
    p = argparse.ArgumentParser(prog="inspector_bench.summarize")
    p.add_argument("--round", type=int, required=True)
    args = p.parse_args(argv)
    round_dir = OUT_ROOT / f"round-{args.round}"
    runs_path = round_dir / "runs.jsonl"
    if not runs_path.is_file():
        print(f"no runs file for round {args.round}: {runs_path}")
        return 2
    raw = [
        RunRecord.model_validate_json(line)
        for line in runs_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    records, dups = dedupe(raw)
    sessions = load_sessions(SESSIONS_DIR)
    models, overrides = load_models(MODELS_PATH)
    metrics = compute_metrics(records, sessions, models)
    ranked, notes = rank(metrics)
    head, dirty, head_notes = _measurement_head(
        _read_meta(round_dir / "meta.json"), _head()
    )
    notes = [*notes, *head_notes]
    if dups:
        notes.append(f"{dups} bản ghi trùng đã bỏ (giữ bản mới nhất).")
    known_sessions = {s.id for s in sessions}
    known_models = {m.id for m in models}
    counted = [
        r
        for r in records
        if r.model_id in known_models and r.session_id in known_sessions
    ]
    if len(counted) < len(records):
        notes.append(
            f"{len(records) - len(counted)} bản ghi bị bỏ qua khi tính tổng "
            "chi phí (model không có trong models.toml hoặc buổi không rõ)."
        )
    seen = {m.model_id for m in metrics}
    path = REPORT_DIR / f"ket-qua-vong-{args.round}.md"
    write_report(
        path,
        args.round,
        head,
        [m for m in models if m.id in seen],
        overrides,
        ranked,
        notes,
        sum(r.cost_usd for r in counted),
        dirty=dirty,
    )
    print(f"wrote {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
