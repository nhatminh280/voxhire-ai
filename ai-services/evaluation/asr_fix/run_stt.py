"""Chạy STT (Whisper qua endpoint OpenAI-compatible) trên âm thanh với prompt theo từ vựng của từng dòng (lớp 1).

    python evaluation/asr_fix/run_stt.py --round lop1 --set techtest --prompt list --dry-run
    python evaluation/asr_fix/run_stt.py --round lop1 --set techtest --prompt list

Prompt mỗi dòng dựng từ `manifests.vocab_for` (cùng hồ sơ kit, cùng pool nhãn, cùng seed với `apply_fix.py`), nên prompt đo
đúng là prompt mà bước chấm sau đó giả định. `--prompt off` không gửi prompt. Ghi `runs/<round>/<set>-<model>-<prompt>.jsonl`
(`id`, `text`, `latency_s`, `duration_s`, `prompt_tokens_est`, `prompt_kind`, `model`, `run_date`...): chỉ số token ước tính,
không bao giờ ghi chữ prompt; file này đọc được bằng `apply_fix.py --source`. Chạy tiếp được khi bị ngắt: dòng thành công
được giữ, dòng lỗi và dòng thiếu được làm lại. Giãn ≥ 60/`--rpm` giây giữa hai request (Groq: 20 request/phút), lời gọi 429
chờ theo Retry-After (stt_call.py). Khoá và URL đọc từ biến môi trường tên `--key-env` / `--base-url-env` (mặc định
STT_VI_API_KEY / STT_VI_BASE_URL), không có thì từ `.env` gốc repo (không source); không bao giờ in khoá. `--dry-run`: in ước
tính (request, USD, phút, cỡ prompt) rồi thoát, không đọc khoá, không gọi STT, không ghi sổ. Chạy thật: chặn nếu đã chi + ước
tính > trần (cost.guard_budget), và ghi một dòng sổ cho lượt chi (cả khi bị ngắt giữa chừng).
"""
import argparse
import datetime
import json
import os
import sys
import time
import wave
from pathlib import Path

import cost
import manifests
import stt_call
from manifests import ASR_FIX_DIR, AI_SERVICES, STT_DIR, kit_rows, load_kit, techtest_rows, vocab_for

if str(AI_SERVICES) not in sys.path:  # chạy `python evaluation/asr_fix/run_stt.py` từ thư mục khác vẫn import được app/
    sys.path.insert(0, str(AI_SERVICES))

from app.asr_fix.prompt import PROMPT_BUDGET, build_whisper_prompt, estimate_tokens  # noqa: E402

SETS = ("kit", "techtest")
PROMPTS = ("off", "list", "natural")
DEFAULT_MODEL = "whisper-large-v3"
USD_PER_HOUR = {"whisper-large-v3": cost.GROQ_V3_USD_PER_H, "whisper-large-v3-turbo": 0.04}  # giá Groq niêm yết 02/11/2026
DEFAULT_RPM = 20  # giới hạn request/phút của Groq (gói miễn phí)


def wav_seconds(path: Path) -> float:
    """Độ dài file WAV (giây), bằng thư viện chuẩn (kit ghi WAV 16 kHz)."""
    with wave.open(str(path), "rb") as w:
        return w.getnframes() / w.getframerate()


def load_rows(args) -> list[dict]:
    """Các dòng cần đo, mỗi dòng có `audio`, `duration_s`, `terms_for_prompt` (từ vựng của dòng, như apply_fix)."""
    _, profiles = load_kit(args.kit_dir)
    all_tt = techtest_rows(args.stt_manifest, args.labels)
    pool = sorted({t for r in all_tt if r["labelled"] for t in r["terms"]})  # như apply_fix: pool từ mọi dòng có nhãn
    rows = all_tt if args.set_name == "techtest" else kit_rows(args.kit_dir, args.data_dir)
    if args.limit:
        rows = rows[: args.limit]
    out = []
    for r in rows:
        r = dict(r)
        if args.audio_dir is not None:
            r["audio"] = str(Path(args.audio_dir) / f"{r['id']}.wav")
        r["vocab"] = vocab_for(r, profiles, pool)
        out.append(r)
    return out


def fill_durations(rows: list[dict]) -> None:
    """`duration_s` từ manifest khi có, không thì đọc file WAV (kit)."""
    for r in rows:
        if not r.get("duration_s"):
            r["duration_s"] = round(wav_seconds(Path(r["audio"])), 3)


def billed_cost(durations: list[float], usd_per_hour: float) -> float:
    """Chi phí STT: mỗi request tính tối thiểu cost.MIN_BILLED_S giây."""
    return sum(max(cost.MIN_BILLED_S, d) for d in durations) / 3600.0 * usd_per_hour


def credentials(base_url_env: str, key_env: str) -> tuple[str, str]:
    """(base_url, key): biến môi trường trước, không có thì `.env` gốc repo (stt_call.read_env). Không bao giờ in."""
    base, key = os.environ.get(base_url_env), os.environ.get(key_env)
    if not (base and key):
        vals = stt_call.read_env((base_url_env, key_env))
        base, key = vals[base_url_env], vals[key_env]
    return base, key


def read_done(path: Path) -> dict[str, dict]:
    """Dòng thành công của lần chạy trước (dòng lỗi và dòng hỏng bị bỏ để làm lại)."""
    done: dict[str, dict] = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:  # dòng cuối bị cắt khi ngắt giữa chừng
                continue
            if isinstance(rec, dict) and "error" not in rec and "id" in rec:
                done[rec["id"]] = rec
    return done


def unique_label(label: str, ledger: Path) -> str:
    """Sổ chỉ nhận một dòng cho mỗi (kind, label): lần chạy tiếp sau khi bị ngắt thêm hậu tố #2, #3..."""
    used = {r.get("label") for r in cost.ledger_rows(ledger) if r.get("kind") == "stt"}
    cand, n = label, 1
    while cand in used:
        n += 1
        cand = f"{label}#{n}"
    return cand


def main(argv: list[str] | None = None, *, sleep=time.sleep, clock=time.monotonic) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--round", required=True, help="tên vòng đo; chỉ so số trong cùng một vòng")
    ap.add_argument("--set", required=True, choices=SETS, dest="set_name")
    ap.add_argument("--prompt", required=True, choices=PROMPTS)
    ap.add_argument("--model", default=DEFAULT_MODEL)
    ap.add_argument("--usd-per-hour", type=float, default=None,
                    help="giá USD mỗi giờ âm thanh; bắt buộc với model ngoài bảng giá (endpoint tự host: 0)")
    ap.add_argument("--base-url-env", default="STT_VI_BASE_URL")
    ap.add_argument("--key-env", default="STT_VI_API_KEY")
    ap.add_argument("--rpm", type=float, default=DEFAULT_RPM, help="số request tối đa mỗi phút (giãn ≥ 60/rpm giây)")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--limit", type=int, default=None, help="chỉ N dòng đầu")
    ap.add_argument("--out-dir", type=Path, help="mặc định runs/<round>")
    ap.add_argument("--ledger", type=Path, default=cost.LEDGER)
    ap.add_argument("--kit-dir", type=Path, default=ASR_FIX_DIR / "kit")
    ap.add_argument("--data-dir", type=Path, default=ASR_FIX_DIR / "data")
    ap.add_argument("--stt-manifest", type=Path, default=STT_DIR / "manifest.techtest.jsonl")
    ap.add_argument("--labels", type=Path, default=ASR_FIX_DIR / "data" / "techtest-terms.jsonl")
    ap.add_argument("--audio-dir", type=Path, default=None, help="thư mục <id>.wav (mặc định: đường dẫn của manifest)")
    args = ap.parse_args(argv)
    if args.rpm <= 0:
        ap.error("--rpm phải > 0")
    price = args.usd_per_hour if args.usd_per_hour is not None else USD_PER_HOUR.get(args.model)
    if price is None:
        raise SystemExit(f"Không có giá cho model {args.model!r}: thêm --usd-per-hour (endpoint tự host: 0).")

    rows = load_rows(args)
    fill_durations(rows)
    kind = None if args.prompt == "off" else args.prompt
    for r in rows:  # prompt của dòng; chỉ giữ số token ước tính, không giữ chữ trong file ra
        r["prompt"] = build_whisper_prompt(r["vocab"], kind) if kind else ""
        r["prompt_tokens_est"] = estimate_tokens(r["prompt"]) if r["prompt"] else 0

    out_dir = args.out_dir or ASR_FIX_DIR / "runs" / args.round
    out_path = out_dir / f"{args.set_name}-{args.model.replace('/', '_')}-{args.prompt}.jsonl"
    done = read_done(out_path)
    todo = [r for r in rows if r["id"] not in done]
    est = billed_cost([r["duration_s"] for r in todo], price)
    interval = 60.0 / args.rpm
    toks = [r["prompt_tokens_est"] for r in rows]
    label = f"{args.round}/{args.set_name}-{args.model}-{args.prompt}"
    print(f"{label}: {len(todo)} request ({len(done)} đã có, {len(rows)} dòng), âm thanh "
          f"{sum(r['duration_s'] for r in todo):.0f} s, tính phí {sum(max(cost.MIN_BILLED_S, r['duration_s']) for r in todo):.0f} s "
          f"(tối thiểu {cost.MIN_BILLED_S:.0f} s mỗi request), ước tính {est:.4f} USD ({price} USD/giờ"
          f"{', endpoint tự host: 0 USD' if price == 0 else ''}), đã chi {cost.spent(args.ledger):.4f} USD, trần {cost.CAP_USD:.2f} USD")
    print(f"  nhịp {args.rpm:g} request/phút (≥ {interval:.1f} s giữa hai request) -> ≥ {len(todo) * interval / 60:.1f} phút; "
          f"prompt {args.prompt}: ước tính token trung bình {sum(toks) / max(len(toks), 1):.0f}, lớn nhất {max(toks, default=0)} "
          f"(ngân sách {PROMPT_BUDGET})")
    cost.guard_budget(est, args.ledger)
    if args.dry_run:
        return 0
    if not todo:
        print("không còn gì để chạy")
        return 0
    missing = [r["audio"] for r in todo if not Path(r["audio"]).is_file()]
    if missing:
        raise SystemExit(f"Thiếu {len(missing)} file âm thanh (đầu tiên: {missing[0]}); chưa gọi STT.")

    base_url, key = credentials(args.base_url_env, args.key_env)
    out_dir.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_suffix(".jsonl.tmp")  # ghi lại phần đã xong qua file tạm: bị ngắt giữa chừng cũng không mất
    tmp.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in done.values()), encoding="utf-8")
    tmp.replace(out_path)
    ok_durations: list[float] = []
    attempted = 0
    last_start = None
    try:
        with out_path.open("a", encoding="utf-8") as f:
            for i, r in enumerate(todo, 1):
                if last_start is not None:
                    sleep(max(0.0, last_start + interval - clock()))
                last_start = clock()
                attempted += 1
                try:
                    resp, lat, n429 = stt_call.transcribe(base_url, key, args.model, Path(r["audio"]), r["prompt"] or None)
                    rec = {"id": r["id"], "set": args.set_name, "model": args.model, "prompt_kind": kind,
                           "prompt_tokens_est": r["prompt_tokens_est"], "duration_s": r["duration_s"],
                           "text": resp.get("text", ""), "latency_s": round(lat, 3), "retries_429": n429,
                           "run_date": datetime.date.today().isoformat()}
                    ok_durations.append(r["duration_s"])
                except RuntimeError as e:  # stt_call không đưa chi tiết request (khoá) vào thông báo
                    rec = {"id": r["id"], "set": args.set_name, "model": args.model, "error": str(e)}
                    print(f"  lỗi ở {r['id']}: {e}", flush=True)
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
                f.flush()
                if i % 25 == 0 or i == len(todo):
                    print(f"  {i}/{len(todo)}", flush=True)
    finally:  # ngắt giữa chừng (Ctrl-C, mất mạng) vẫn ghi tiền đã chi cho các request đã gọi
        if attempted:
            cost.record("stt", unique_label(label, args.ledger), est, billed_cost(ok_durations, price), args.ledger)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
