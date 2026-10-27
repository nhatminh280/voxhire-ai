"""Command line: run scenarios, or play a session by hand (docs/thiet-ke-bo-xuong.md §8, §8b).

    python -m app.orchestrator.run scenarios/01_intern_binh_thuong.json --variant V3
    python -m app.orchestrator.run --all --log-dir logs
    python -m app.orchestrator.run --manual --level intern --variant V3
"""

from __future__ import annotations

import argparse
import sys
from collections import Counter
from pathlib import Path
from typing import Any

from app.contracts import InterviewContext, SeniorityLevel, Variant
from app.orchestrator.logs import SessionLogger
from app.orchestrator.scenario import Scenario, check_expectations, load_scenario, run_scenario

SCENARIO_DIR = Path(__file__).resolve().parents[2] / "scenarios"


def fmt_ts(ts: float, t0: float) -> str:
    """Session time relative to the scheduled time: T-05:00, T+12:30."""
    sign, d = ("-" if ts < t0 else "+"), abs(ts - t0)
    return f"T{sign}{int(d // 60):02d}:{int(d % 60):02d}"


def describe(entry: dict[str, Any], t0: float) -> list[str]:
    """Human-readable lines for one trace entry."""
    ev = entry["event"]
    if ev["type"] == "agent_turn" and not ev.get("text") and entry["from"] == entry["to"] and not entry["rejected"]:
        return []  # the agent chose to stay silent: nothing to show
    head = f"[{fmt_ts(ev['ts'], t0)}] {ev['type']}"
    if entry["from"] != entry["to"]:
        head += f"  {entry['from']} → {entry['to']}"
    if entry["rejected"]:
        head += f"  ✗ TỪ CHỐI: {entry['rejected']}"
    lines = [head]
    if ev["type"] == "agent_turn" and ev.get("text"):
        lines.append(f"      agent: {ev['text']}")
    if ev["type"] == "candidate_spoke":
        lines.append(f"      ứng viên: {ev['text']}")
    for eff in entry["effects"]:
        kind = eff["type"]
        if kind == "notify_hr":
            lines.append(f"      → HR: {eff['message']}")
        elif kind == "warn_candidate":
            lines.append(f"      → cảnh báo trên màn hình ứng viên: {eff['episode_kind']}")
        elif kind == "part_intro":
            lines.append(f"      → màn hình: phần {eff['phase']}, {eff['items']} mục, {eff['minutes']} phút")
        elif kind == "timer_warning":
            lines.append(f"      → đồng hồ đổi màu: còn {eff['remaining_s'] / 60:.1f} phút ({eff['phase']})")
        elif kind == "say":
            lines.append(f"      agent (câu cố định): {eff['text']}")
    return lines


def summary(ctx: InterviewContext) -> list[str]:
    lines = [f"Trạng thái cuối: {ctx.state.value}"
             + (f" (lý do: {ctx.end_reason.value})" if ctx.end_reason else "")]
    if ctx.quiz_result:
        q = ctx.quiz_result
        lines.append(f"Trắc nghiệm: đúng {q.correct}/{q.total}, kỹ năng làm sai: {q.wrong_skills or '—'}")
    for p in ctx.problem_results:
        how = "tự nộp khi hết giờ" if p.auto_submitted else ("nộp sớm" if p.early else "nộp")
        lines.append(f"Bài {p.index + 1}: {how}")
    by_kind = Counter(f"{q.source.value}/{q.guard.value}" for q in ctx.question_log)
    lines.append(f"Câu hỏi của agent ({ctx.variant.value}): {len(ctx.question_log)} câu {dict(by_kind)}")
    if ctx.report:
        r = ctx.report
        lines.append(f"Báo cáo: {r.validity.value}, điểm {r.scorecard.overall_score}, "
                     f"{r.scorecard.recommendation.value}, đủ buổi={r.complete}, "
                     f"vào trễ={r.late_join_s}, hệ tự chọn={r.hr_auto_decided}, cờ bằng chứng={len(r.evidence_flags)}")
    return lines


def _run_one(path: Path, variant: Variant | None, quiet: bool, log_dir: str | None = None) -> int:
    try:
        scn = load_scenario(path)
    except (OSError, ValueError) as exc:  # missing file, bad JSON, bad schema
        print(f"Không đọc được kịch bản {path}: {exc}", file=sys.stderr)
        return 2
    v = variant or scn.variant
    t0 = scn.request.scheduled_at
    on_trace = None if quiet else (lambda trace: [print(line) for e in trace for line in describe(e, t0)])
    logger = SessionLogger(log_dir) if log_dir else None
    driver = run_scenario(scn, variant=v, on_trace=on_trace, logger=logger)
    ctx = driver.ctx
    problems = check_expectations(ctx, scn.expectations_for(v), driver.trace)
    if not quiet:
        print("\n".join(summary(ctx)))
    _verdict(scn, v, problems)
    return 0 if not problems else 1


def _verdict(scn: Scenario, v: Variant, problems: list[str]) -> None:
    if problems:
        print(f"KHÔNG ĐẠT  {scn.name} [{v.value}]: " + "; ".join(problems))
    else:
        print(f"ĐẠT  {scn.name} [{v.value}]")


def _run_all(log_dir: str | None = None) -> int:
    logger = SessionLogger(log_dir) if log_dir else None
    failed = 0
    for path in sorted(SCENARIO_DIR.glob("*.json")):
        scn = load_scenario(path)
        for v in scn.variants():
            driver = run_scenario(scn, variant=v, logger=logger)
            problems = check_expectations(driver.ctx, scn.expectations_for(v), driver.trace)
            _verdict(scn, v, problems)
            failed += bool(problems)
    return 0 if failed == 0 else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.orchestrator.run",
                                     description="Chạy kịch bản của bộ xương Orchestrator.")
    parser.add_argument("scenario", nargs="?", help="file kịch bản .json")
    parser.add_argument("--variant", choices=[v.value for v in Variant], help="ghi đè phiên bản trong kịch bản")
    parser.add_argument("--all", action="store_true", help="chạy mọi kịch bản trong scenarios/")
    parser.add_argument("--quiet", action="store_true", help="chỉ in kết quả")
    parser.add_argument("--log-dir", help="ghi log JSONL vào thư mục này")
    parser.add_argument("--manual", action="store_true", help="chế độ chạy tay")
    parser.add_argument("--level", default="intern", choices=["intern", "junior", "mid", "senior"],
                        help="cấp của buổi chạy tay")
    parser.add_argument("--live", action="store_true", help="với --manual: dùng agent phỏng vấn thật (cần key trong .env)")
    args = parser.parse_args(argv)
    if args.manual:
        from app.orchestrator.manual import run_manual  # lazy: manual.py imports this module

        return run_manual(SeniorityLevel(args.level), Variant(args.variant or "V3"), log_dir=args.log_dir,
                          live=args.live)
    if args.all:
        return _run_all(args.log_dir)
    if args.scenario:
        return _run_one(Path(args.scenario), Variant(args.variant) if args.variant else None,
                        args.quiet, args.log_dir)
    parser.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
