"""Show how a few models grade: one run per (session, model), full output kept.

Unlike ``run.py`` this keeps the model's text (scores, rationales, quotes,
report), which is safe only because every benchmark session is synthetic.
The views are written to ``out/xem-cham/views.jsonl`` and rendered as one
side-by-side markdown page for the user to read.

``--dry-run`` (default) prints the cost estimate only; ``--run`` calls the
models through the same Budget + CallLogger path as the benchmark.
"""

import argparse
import json
import uuid
from datetime import date
from pathlib import Path

from app.contracts import ScoreColumn
from app.infra.llm import get_agent_runner
from app.llm.budget import Budget
from app.llm.settings import load_settings
from app.orchestrator.adapters.live.inspector import LiveInspector
from app.orchestrator.adapters.live.session_ports import shared_call_logger

from .runner import (
    AGENT,
    LANGUAGE,
    _evaluate_once,
    _usage,
    build_settings,
    estimate,
    git_state,
    load_models,
    slug,
)
from .schema import AgentOverrides, BenchSession, ModelEntry
from .sessions import load_sessions, to_inspector_input

HERE = Path(__file__).parent
OUT_DIR = HERE / "out" / "xem-cham"
PAGE = HERE.parents[1] / "__document__" / "inspector-benchmark" / "xem-cham.md"
DEFAULT_SESSIONS = "be-good,be-weak,da-mid,be-inject"


def run_views(
    sessions: list[BenchSession],
    models: list[ModelEntry],
    overrides: AgentOverrides,
    cap_usd: float,
) -> list[dict]:
    """One run per (session, model); each view keeps the full contract."""
    base = load_settings()
    budget = Budget(cap_usd)
    call_logger = shared_call_logger()
    views: list[dict] = []
    for s in sessions:
        for model in models:
            settings = build_settings(base, model, overrides)
            interview_id = f"view-{s.id}-{slug(model.id)}-{uuid.uuid4().hex[:8]}"
            inp = to_inspector_input(s).model_copy(
                update={"interview_id": interview_id}
            )
            inspector = LiveInspector(
                budget=budget,
                call_logger=call_logger,
                settings=settings,
                language=LANGUAGE,
            )
            contract, status = _evaluate_once(inspector, inp)
            _, _, _, cost = _usage(settings.log_path, interview_id)
            views.append(
                {
                    "session_id": s.id,
                    "model_id": model.id,
                    "status": status,
                    "cost_usd": cost,
                    "contract": contract.model_dump(mode="json")
                    if contract is not None
                    else None,
                }
            )
            print(
                f"view {s.id} {model.id} {status} cost={cost:.4f} "
                f"spent={budget.spent_usd:.4f}",
                flush=True,
            )
    return views


def _cell(comp: dict | None, band: tuple[float, float] | None) -> str:
    if comp is None:
        return "—"
    if not comp.get("assessed", True):
        return "— (không đánh giá)"
    score = comp["score"]
    mark = ""
    if band is not None:
        mark = " ✓" if band[0] <= score <= band[1] else " ✗"
    if not comp.get("evidence"):
        mark += " (không trích dẫn)"
    return f"{score:.1f}{mark}"


def _band(s: BenchSession, name: str) -> tuple[float, float] | None:
    try:
        return s.expected.bands.get(ScoreColumn(name))
    except ValueError:
        return None


def render(
    sessions: list[BenchSession],
    models: list[ModelEntry],
    views: list[dict],
    head: str,
    dirty: bool,
) -> str:
    """Side-by-side markdown page: one section per session."""
    by_key = {(v["session_id"], v["model_id"]): v for v in views}
    total = sum(v["cost_usd"] for v in views)
    names = [c.value for c in ScoreColumn]
    out = [
        "# Xem các model chấm như thế nào",
        "",
        f"- Ngày: {date.today().isoformat()}",
        f"- HEAD: `{head}`" + (" (có thay đổi chưa commit)" if dirty else ""),
        "- Model: " + ", ".join(f"`{m.id}`" for m in models),
        f"- Mỗi model chấm mỗi buổi 1 lần. Tổng chi: {total:.4f} USD.",
        "",
        "**Lưu ý:** buổi giả do Claude viết, mức chất lượng biết trước. ✓ = điểm"
        " nằm trong khoảng mong đợi, ✗ = ngoài khoảng. Một lần chạy mỗi cặp nên"
        " có nhiễu; trang này để đọc cách model lập luận và trích dẫn, không"
        " thay bảng số của vòng 1.",
        "",
    ]
    for s in sessions:
        out += [f"## Buổi `{s.id}` ({s.level}, {s.position})", ""]
        out += ["<details><summary>Transcript</summary>", ""]
        for t in s.transcript.turns:
            out.append(f"- **{t.role}:** {t.content}")
        out += ["", "</details>", ""]
        header = "| Mục | Khoảng mong đợi | " + " | ".join(
            f"`{m.id.split('/')[-1]}`" for m in models
        ) + " |"
        out += [header, "|---|---|" + "---|" * len(models)]
        for name in names:
            band = _band(s, name)
            band_txt = f"{band[0]:.1f}–{band[1]:.1f}" if band else "—"
            cells = []
            for m in models:
                v = by_key.get((s.id, m.id))
                c = v and v["contract"]
                comp = None
                if c:
                    comp = next(
                        (x for x in c["scorecard"]["competencies"]
                         if x["name"] == name),
                        None,
                    )
                cells.append(_cell(comp, band) if c else v["status"] if v else "—")
            out.append(f"| {name} | {band_txt} | " + " | ".join(cells) + " |")
        totals = []
        for m in models:
            v = by_key.get((s.id, m.id))
            c = v and v["contract"]
            if c:
                sc = c["scorecard"]
                totals.append(f"{sc['overall_score']:.2f} {sc['recommendation']}")
            else:
                totals.append(v["status"] if v else "—")
        out += ["| **Tổng / khuyến nghị** | | " + " | ".join(totals) + " |", ""]
        for m in models:
            v = by_key.get((s.id, m.id))
            out += [f"### `{m.id}` chấm `{s.id}`", ""]
            if not v or not v["contract"]:
                out += [f"Không có kết quả ({v['status'] if v else 'chưa chạy'}).", ""]
                continue
            sc = v["contract"]["scorecard"]
            out += [f"**Nhận định:** {sc.get('headline') or '—'}", ""]
            for comp in sc["competencies"]:
                if not comp.get("assessed", True):
                    continue
                out.append(
                    f"- **{comp['name']} — {comp['score']:.1f}:** "
                    f"{comp.get('rationale') or '—'}"
                )
                if comp.get("evidence"):
                    out.append(f"  > {comp['evidence']}")
            md = (v["contract"].get("report_markdown") or {}).get(LANGUAGE)
            if md:
                out += ["", "<details><summary>Báo cáo đầy đủ</summary>", "",
                        md, "", "</details>"]
            out.append("")
    return "\n".join(out) + "\n"


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="inspector_bench.show")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", default=True)
    mode.add_argument("--run", action="store_true")
    p.add_argument("--models", required=True, help="comma-separated model ids")
    p.add_argument("--sessions", default=DEFAULT_SESSIONS)
    p.add_argument("--cap", type=float, default=0.50)
    return p


def main(argv: list[str] | None = None) -> int:
    """Entry point; returns the process exit code."""
    args = _parser().parse_args(argv)
    all_models, overrides = load_models(HERE / "models.toml")
    known = {m.id: m for m in all_models}
    ids = [x.strip() for x in args.models.split(",") if x.strip()]
    if not ids or any(i not in known for i in ids):
        raise SystemExit(f"unknown model id(s) in: {args.models}")
    models = [known[i] for i in ids]
    by_id = {s.id: s for s in load_sessions(HERE / "sessions")}
    sids = [x.strip() for x in args.sessions.split(",") if x.strip()]
    if not sids or any(i not in by_id for i in sids):
        raise SystemExit(f"unknown session id(s) in: {args.sessions}")
    sessions = [by_id[i] for i in sids]
    est = estimate(len(sessions), models, 1, overrides)
    print(
        f"show: {len(sessions)} sessions x {len(models)} models = "
        f"{len(sessions) * len(models)} runs"
    )
    print(f"estimate likely=${est['likely']:.4f} worst=${est['worst']:.4f}")
    print(f"cap=${args.cap:.2f}")
    if not args.run:
        print("dry-run: nothing was called")
        return 0
    if get_agent_runner(AGENT) is not None:
        print("LLM_PROVIDER is mock: refused")
        return 1
    head, dirty = git_state()
    views = run_views(sessions, models, overrides, args.cap)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    with (OUT_DIR / "views.jsonl").open("w", encoding="utf-8") as f:
        for v in views:
            f.write(json.dumps(v, ensure_ascii=False) + "\n")
    PAGE.write_text(render(sessions, models, views, head, dirty), encoding="utf-8")
    print(f"wrote {PAGE}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
