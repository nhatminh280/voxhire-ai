"""Chạy thử Inspector thật qua OpenRouter (dữ liệu giả, đúng 2 lần).

    cd ai-services
    .venv/bin/python scripts/smoke_inspector_openrouter.py            # --dry-run
    .venv/bin/python scripts/smoke_inspector_openrouter.py --run      # gọi thật

--dry-run (mặc định) chỉ in ước tính chi phí từ bảng giá: không dựng client,
không đọc khoá API, không gọi LLM. --run tốn tiền thật (trần cứng 0,20 USD).
Không bao giờ in transcript, chữ do model trả về hay khoá API.
Nếu provider đang bật là mock thì --run dùng Inspector mock, không tốn tiền.
Mỗi lần chạy có id riêng (hậu tố ngẫu nhiên) và chỉ đếm dòng log mới.
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
import time
import uuid
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.agents.inspector.domain.tools import (  # noqa: E402
    _QUOTE_WARNING as QUOTE_WARNING,
)
from app.llm.settings import load_settings  # noqa: E402

RUNS = 2
CALLS_PER_RUN = 15
MAX_ATTEMPTS = 2
TOKENS_IN, TOKENS_OUT = 6000, 300
CAP_USD = 0.20


def dry_run() -> None:
    settings = load_settings()
    model = settings.for_agent("inspector").model
    price = settings.prices[model]
    per_call = (
        TOKENS_IN * price.input_per_m + TOKENS_OUT * price.output_per_m
    ) / 1_000_000
    per_run = CALLS_PER_RUN * per_call
    worst_run = per_run * MAX_ATTEMPTS
    print("DRY-RUN: không gọi mạng, không đọc khoá API")
    print(f"model Inspector: {model}")
    print(f"giá USD/1M token: vào {price.input_per_m}, ra {price.output_per_m}")
    print(
        f"mỗi lần gọi: ~{TOKENS_IN} token vào, ~{TOKENS_OUT} ra "
        f"= {per_call:.5f} USD"
    )
    print(f"mỗi lần chạy: {CALLS_PER_RUN} lần gọi = {per_run:.4f} USD")
    print(f"  tối đa 2 lần thử: {worst_run:.4f} USD")
    print(
        f"{RUNS} lần chạy: {RUNS * per_run:.4f} USD, "
        f"tối đa {RUNS * worst_run:.4f} USD"
    )
    print(f"trần cứng Budget: {CAP_USD:.2f} USD")


def _log_lines(path: Path, interview_id: str, since: float) -> list[dict]:
    """Dòng log của interview_id có ts >= since; bỏ qua dòng hỏng."""
    if not path.exists():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not isinstance(row, dict):
            continue
        if row.get("interview_id") != interview_id:
            continue
        if (row.get("ts") or 0) >= since:
            rows.append(row)
    return rows


def _synthetic_input(interview_id: str):
    """Dữ liệu giả (cấp thực tập, 2 bài code), chữ hiển nhiên là giả."""
    from app.contracts import TranscriptContract, TranscriptTurn
    from app.orchestrator.ports import inspector_input
    from test.orchestrator.factories import S, at_state

    inp = inspector_input(at_state(S.in_coding))
    turns = [
        TranscriptTurn(role="agent", content="Câu hỏi giả số một về SQL?"),
        TranscriptTurn(role="candidate", content="Trả lời giả: dùng index."),
        TranscriptTurn(role="agent", content="Câu hỏi giả số hai về Docker?"),
        TranscriptTurn(role="candidate", content="Trả lời giả: chưa dùng Docker."),
    ]
    return inp.model_copy(
        update={
            "interview_id": interview_id,
            "transcript": TranscriptContract(interview_id=interview_id, turns=turns),
        }
    )


def real_run() -> None:
    from app.infra.llm import get_agent_runner
    from app.llm.budget import Budget
    from app.orchestrator.adapters.live.inspector import LiveInspector
    from app.orchestrator.adapters.live.session_ports import shared_call_logger

    logging.disable(logging.WARNING)  # chỉ in phần tóm tắt của script
    settings = load_settings()
    if get_agent_runner("inspector") is not None:
        print("provider đang bật là MOCK: dùng Inspector mock, không gọi trả tiền")
    log_path = Path(settings.log_path)
    suffix = uuid.uuid4().hex[:8]
    started = time.time()
    budget = Budget(CAP_USD)
    inspector = LiveInspector(
        budget=budget,
        call_logger=shared_call_logger(),
        settings=settings,
        language="vi",
    )
    for n in range(1, RUNS + 1):
        interview_id = f"smoke-inspector-{suffix}-{n}"
        print(f"--- lần chạy {n} ({interview_id})")
        try:
            sc = inspector.evaluate(_synthetic_input(interview_id)).scorecard
        except Exception as exc:  # chỉ in tên lớp lỗi, không in nội dung
            print(f"LỖI: {type(exc).__name__}")
            sc = None
        rows = _log_lines(log_path, interview_id, started)
        inspector_rows = [r for r in rows if r.get("agent") == "inspector"]
        costs = [r.get("cost_usd") or 0.0 for r in inspector_rows]
        sources = Counter(r.get("cost_source") for r in inspector_rows)
        print(f"số lần gọi LLM: {len(inspector_rows)}")
        print(
            "token vào/ra: "
            f"{sum(r.get('input_tokens') or 0 for r in inspector_rows)}/"
            f"{sum(r.get('output_tokens') or 0 for r in inspector_rows)}"
        )
        print(f"chi phí lần này: {sum(costs):.5f} USD")
        print(f"cost_source: {dict(sources)}")
        if sc is not None:
            print(f"cột assessed: {sum(c.assessed for c in sc.competencies)}/5")
            print(f"khuyến nghị: {sc.recommendation.value}")
            warned = any(QUOTE_WARNING in c.rationale for c in sc.competencies)
            print(f"cảnh báo trích dẫn: {'có' if warned else 'không'}")
    print(f"--- tổng đã chi: {budget.spent_usd:.5f} USD (trần {CAP_USD:.2f})")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="mặc định")
    mode.add_argument("--run", action="store_true", help="gọi LLM thật")
    args = parser.parse_args()
    real_run() if args.run else dry_run()


if __name__ == "__main__":
    main()
