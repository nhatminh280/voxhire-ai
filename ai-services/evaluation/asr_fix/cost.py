# chép từ evaluation/stt/run_groq.py @ af706e4, không sửa logic (GROQ_V3_USD_PER_H = giá groq-v3, GROQ_PRICE_CHECKED, MIN_BILLED_S)
"""Giá STT/LLM và sổ chi phí: chặn khi tổng đã chi + ước tính vượt trần CAP_USD."""
import json
from datetime import datetime
from pathlib import Path

ASR_FIX_DIR = Path(__file__).resolve().parent
CAP_USD = 2.0  # trần tổng cho cả đợt đo (gồm LLM phỏng vấn của bộ live)
GROQ_V3_USD_PER_H = 0.111  # whisper-large-v3, USD mỗi giờ âm thanh
GROQ_PRICE_CHECKED = "2026-11-02"  # ngày đọc giá trên (không phải ngày chạy)
MIN_BILLED_S = 10.0  # Groq tính tối thiểu 10 giây mỗi request
LEDGER = ASR_FIX_DIR / "runs" / "cost-ledger.jsonl"


def stt_cost(durations: list[float]) -> float:
    """Chi phí Groq v3 cho các đoạn âm thanh (giây), mỗi đoạn tính tối thiểu MIN_BILLED_S."""
    return sum(max(MIN_BILLED_S, d) for d in durations) / 3600.0 * GROQ_V3_USD_PER_H


def llm_cost(calls: int, in_tokens: float, out_tokens: float, price_in_per_m: float, price_out_per_m: float) -> float:
    """Chi phí LLM: `calls` lần gọi, mỗi lần `in_tokens` token vào và `out_tokens` token ra; giá USD mỗi triệu token."""
    return calls * (in_tokens * price_in_per_m + out_tokens * price_out_per_m) / 1e6


def ledger_rows(ledger: Path) -> list[dict]:
    if not Path(ledger).exists():
        return []
    with open(ledger, encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]  # sổ hỏng thì lỗi to, không đoán


def spent(ledger: Path = LEDGER) -> float:
    """Tổng đã chi: mỗi dòng sổ là một lượt chi, tính `actual` nếu có, chưa có thì tính theo `estimate`.

    Một lượt chi chỉ có một dòng mang cả `estimate` và `actual` (xem `record`), nên không thể tính hai lần."""
    return sum(r["actual"] if r.get("actual") is not None else r["estimate"] for r in ledger_rows(ledger))


def guard_budget(estimate: float, ledger: Path = LEDGER) -> None:
    """Dừng (SystemExit) khi đã chi + ước tính vượt CAP_USD."""
    done = spent(ledger)
    if done + estimate > CAP_USD + 1e-9:
        raise SystemExit(f"Dừng: đã chi {done:.4f} USD + ước tính {estimate:.4f} USD vượt trần {CAP_USD:.2f} USD.")


def record(kind: str, label: str, estimate: float, actual: float | None, ledger: Path = LEDGER) -> None:
    """Ghi MỘT dòng cho mỗi lượt chi, mang cả `estimate` và `actual` (`actual` None khi chưa biết số thật).

    Gọi một lần, sau khi chạy xong. Cặp (kind, label) phải duy nhất trong sổ: ghi lại cùng cặp thì ValueError, để
    một lượt chi không bao giờ thành hai dòng (ước tính trước + số thật sau) bị cộng đôi.
    """
    ledger = Path(ledger)
    if any(r.get("kind") == kind and r.get("label") == label for r in ledger_rows(ledger)):
        raise ValueError(f"sổ đã có dòng cho {kind}/{label}: mỗi lượt chi một dòng, hãy đặt nhãn khác")
    ledger.parent.mkdir(parents=True, exist_ok=True)
    row = {"at": datetime.now().astimezone().isoformat(timespec="seconds"), "kind": kind, "label": label,
           "estimate": estimate, "actual": actual}
    with open(ledger, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, ensure_ascii=False) + "\n")
