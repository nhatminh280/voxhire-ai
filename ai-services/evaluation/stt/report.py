"""Render the Markdown benchmark report (Vietnamese) from runs/scores.json.

Usage: python report.py [--date YYYY-MM-DD] [--notes notes.md]
The report holds aggregate numbers only (no bulk transcripts): ViMedCSS asks to verify redistribution rights.
`<!-- NHAN-XET -->` in the template is replaced by the content of --notes (analyst commentary).
"""
import argparse
import json
from datetime import date
from pathlib import Path

import numpy as np

import score

STT_DIR = Path(__file__).resolve().parent
DOC_DIR = STT_DIR.parents[1] / "__document__" / "stt-benchmark"
RUN_ORDER = ["groq-turbo-plain", "groq-turbo-vocab", "groq-v3-plain", "groq-v3-vocab"]
CONDS = ["clean", "noisy", "badmic"]
PRICE = {"groq-turbo": 0.04, "groq-v3": 0.111}
MODEL = {"groq-turbo": "whisper-large-v3-turbo", "groq-v3": "whisper-large-v3"}


def pct(x, d=1):
    return "n/a" if x is None else f"{100 * x:.{d}f}%"


def table(header: list[str], rows: list[list[str]]) -> str:
    out = ["| " + " | ".join(header) + " |", "|" + "|".join("---" for _ in header) + "|"]
    out += ["| " + " | ".join(r) + " |" for r in rows]
    return "\n".join(out)


def label(run: str) -> str:
    cfg, mode = run.rsplit("-", 1)
    return f"`{cfg}` / {mode}"


def build(scores: dict, d: str, notes: str) -> str:
    runs = {k: v for k, v in scores["runs"].items() if k in RUN_ORDER}
    order = [r for r in RUN_ORDER if r in runs]
    P = scores["prompts"]
    sec = []

    # 1. WER / CER
    rows = []
    for r in order:
        row = [label(r)]
        for c in CONDS:
            s = runs[r][f"vimedcss/{c}"]
            raw, flt = s["raw"], s["filt"]
            row.append(f"{pct(raw['wer'])} [{pct(raw['wer_ci'][0])}-{pct(raw['wer_ci'][1])}]")
            row.append(pct(flt["wer"]))
            row.append(pct(raw["cer"]))
        rows.append(row)
    hdr = ["Cấu hình / chế độ"]
    for c in CONDS:
        hdr += [f"{c} WER (CI 95%)", f"{c} WER sau lọc", f"{c} CER"]
    t_wer = table(hdr, rows)

    # 2. code-switch
    rows = []
    for r in order:
        for c in CONDS:
            s = runs[r][f"vimedcss/{c}"]["raw"]
            rows.append([label(r), c, pct(s["cs_wer"]), pct(s["term_acc"]), f"{s['terms']}",
                         f"{pct(s['term_acc_covered'])} (n={s['terms_covered']})",
                         f"{pct(s['term_acc_uncovered'])} (n={s['terms_uncovered']})"])
    t_cs = table(["Cấu hình / chế độ", "Điều kiện", "CS-WER", "Độ đúng thuật ngữ", "Số thuật ngữ",
                  "Đúng: thuật ngữ nằm trong prompt vocab", "Đúng: thuật ngữ ngoài prompt"], rows)

    # 3. paired deltas
    def arrs(run, c, kind="raw"):
        s = runs[run][f"vimedcss/{c}"][kind]
        return np.array(s["err"]), np.array(s["n_words"]), s["ids"]
    rows = []
    for cfg in ("groq-turbo", "groq-v3"):
        if f"{cfg}-plain" in runs and f"{cfg}-vocab" in runs:
            for c in CONDS:
                ea, n, ida = arrs(f"{cfg}-plain", c)
                eb, _, idb = arrs(f"{cfg}-vocab", c)
                if ida != idb:
                    continue
                pt, lo, hi = score.paired_delta_ci(ea, eb, n)
                rows.append([f"`{cfg}`: vocab trừ plain", c, f"{100 * pt:+.1f} điểm", f"[{100 * lo:+.1f}; {100 * hi:+.1f}]",
                             "có" if (lo > 0 or hi < 0) else "không"])
    for mode in ("plain", "vocab"):
        if f"groq-turbo-{mode}" in runs and f"groq-v3-{mode}" in runs:
            for c in CONDS:
                ea, n, ida = arrs(f"groq-turbo-{mode}", c)
                eb, _, idb = arrs(f"groq-v3-{mode}", c)
                if ida != idb:
                    continue
                pt, lo, hi = score.paired_delta_ci(ea, eb, n)
                rows.append([f"{mode}: v3 trừ turbo", c, f"{100 * pt:+.1f} điểm", f"[{100 * lo:+.1f}; {100 * hi:+.1f}]",
                             "có" if (lo > 0 or hi < 0) else "không"])
    t_delta = table(["So sánh (WER, chưa lọc)", "Điều kiện", "Chênh lệch", "CI 95% ghép cặp", "Khác biệt rõ (CI không chứa 0)"], rows)

    # 4. hallucination
    rows = []
    for r in order:
        s = runs[r]["nonspeech/clean"]
        k = s["by_kind"]
        det = "; ".join(f"{name}: {v['raw']}→{v['filt']}/{v['n']}" for name, v in sorted(k.items()))
        why = ", ".join(f"{k} {v}" for k, v in sorted(s["drop_reasons"].items())) or "không có"
        rows.append([label(r), f"{pct(s['halluc_raw'])} ({round(s['halluc_raw'] * s['n'])}/{s['n']})",
                     f"{pct(s['halluc_filt'])} ({round(s['halluc_filt'] * s['n'])}/{s['n']})", det, why,
                     f"{s['max_no_speech_prob']:.2f} / {s['min_avg_logprob']:.2f}"])
    t_hal = table(["Cấu hình / chế độ", "Bịa trước lọc", "Bịa sau lọc", "Theo loại clip (trước→sau lọc / số clip)",
                   "Segment bị bỏ theo luật (số segment)", "no_speech_prob lớn nhất / avg_logprob nhỏ nhất"], rows)

    # 5. false drop
    rows = []
    for r in order:
        row = [label(r)]
        for c in CONDS:
            s = runs[r][f"vimedcss/{c}"]
            wiped = round(s["false_drop"] * s["n"])
            row.append(f"{pct(s['false_drop'])} ({wiped}, trong đó {s['false_drop_good']} đúng phần lớn) / "
                       f"{pct(s['filter_changed'])} / {pct(s['raw']['empty'])}")
        rows.append(row)
    t_fd = table(["Cấu hình / chế độ"] + [f"{c}: cắt nhầm / lọc có đổi chữ / rỗng sẵn" for c in CONDS], rows)

    # 6. latency
    rows = []
    for r in order:
        sp = [runs[r][f"vimedcss/{c}"] for c in CONDS]
        ns = runs[r]["nonspeech/clean"]
        rows.append([label(r)] + [f"{s['latency_p50']:.2f} / {s['latency_p95']:.2f}" for s in sp]
                    + [f"{ns['latency_p50']:.2f} / {ns['latency_p95']:.2f}"])
    t_lat = table(["Cấu hình / chế độ"] + [f"ViMedCSS {c} (s)" for c in CONDS] + ["Không lời (s)"], rows)

    # 7. cost and retries
    rows = []
    for r in order:
        cfg = r.rsplit("-", 1)[0]
        s = runs[r]
        cost = s["billed_s"] / 3600 * PRICE[cfg]
        rows.append([label(r), str(s["requests"]), str(s["errors"]), f"{s['audio_s']:.0f}", f"{s['billed_s']:.0f}",
                     f"${cost:.4f}", f"${PRICE[cfg] * s['billed_s'] / s['audio_s']:.3f}", str(s["retries_429"])])
    total = sum(runs[r]["billed_s"] / 3600 * PRICE[r.rsplit('-', 1)[0]] for r in order)
    t_cost = table(["Cấu hình / chế độ", "Request", "Lỗi", "Giây âm thanh", "Giây tính phí (tối thiểu 10 s/request)",
                    "Chi phí ước tính", "USD / giờ âm thanh (đã tính luật 10 s)", "Số lần 429"], rows)

    n_speech = runs[order[0]]["vimedcss/clean"]["n"]
    n_ns = runs[order[0]]["nonspeech/clean"]["n"]
    sec.append(f"""# Kết quả benchmark STT tiếng Việt: Groq Whisper ({d})

Một lượt chạy duy nhất ngày {d}, chỉ so sánh các số trong báo cáo này với nhau. Mã nguồn: `ai-services/evaluation/stt/`
(`prepare.py`, `run_groq.py`, `score.py`, `report.py`). Phạm vi lượt này: **Groq** (`whisper-large-v3-turbo`, `whisper-large-v3`),
hai chế độ `plain` và `vocab`. Các cấu hình tự host trên Kaggle (PhoWhisper-large, Whisper large-v3 CT2) và Azure chưa chạy.

## Tóm tắt

<!-- NHAN-XET -->{notes}

## Phạm vi dữ liệu

| Bộ | Nguồn | License | Đã dùng |
|---|---|---|---|
| ViMedCSS (test) | HF `tensorxt/ViMedCSS` (arXiv 2602.12911) | CC-BY-4.0 theo dataset card; card yêu cầu tự kiểm tra quyền sử dụng, âm thanh gốc từ YouTube, dùng cho nghiên cứu | {n_speech} câu × 3 điều kiện (clean, noisy, badmic), 12,95 phút mỗi điều kiện |
| Clip không lời | Tự tạo: 5 im lặng số, 5 nhiễu trắng -60 dBFS, 30 clip nhiễu MUSAN | MUSAN: CC BY 4.0 (bản mirror HF `corypaik/musan`) | {n_ns} clip, 7,5 phút |
| GigaSpeech 2 (vi, test) | HF `speechcolab/gigaspeech2` | Gated (form + HF_TOKEN); điều khoản chỉ cho nghiên cứu/giáo dục phi thương mại, áp dụng cả cho nhân viên của công ty vì lợi nhuận | **Không có**: chưa có quyền truy cập |

**GigaSpeech 2 không nằm trong báo cáo này.** Bộ này bị gated, môi trường chạy không có HF_TOKEN và chưa kiểm tra điều khoản
phi thương mại so với tư cách công ty của the company. Hệ quả: toàn bộ số WER/CS-WER đến từ một bộ duy nhất, **miền y khoa**
(không phải IT, không phải hội thoại tự nhiên), và chưa có phép thử "prompt IT cố định có làm hại câu không liên quan không"
trên lời nói thật. Mã chấm điểm xử lý mọi tập có trong `runs/`; khi có quyền truy cập, chạy `prepare.py --sets gigaspeech2`
rồi chạy lại là đủ (cần thêm nhánh tập trong `score.py`, hiện chỉ có `vimedcss` và `nonspeech`).

## Cách đo

- Tham số gọi: `language=vi`, `temperature=0`, `response_format=verbose_json`. Chuẩn hoá chấm điểm: một hàm `normalize` cho mọi hệ thống
  (NFC, chữ thường, bỏ dấu câu, giữ dấu thanh, tách theo khoảng trắng). **Chữ số được giữ nguyên và số thập phân bị tách**
  (`0,98` thành `0 98`), nên khi STT viết số bằng chữ ("không phẩy chín tám") thì tính là lỗi dù đọc đúng.
- WER/CER gộp theo toàn bộ câu (tổng lỗi / tổng từ). CI 95% bằng bootstrap theo câu (2000 lần, seed 0). So sánh hai cấu hình dùng
  bootstrap ghép cặp trên cùng các câu.
- **Nhãn code-switch (`en_spans`) do người chú thích ViMedCSS đánh dấu**: gồm cả từ mượn, phiên âm và tên riêng, không chỉ tiếng Anh thuần.
  *Độ đúng thuật ngữ* = tỉ lệ thuật ngữ xuất hiện đủ và liền nhau (sau chuẩn hoá) trong kết quả. *CS-WER* = lỗi thay thế/xoá trên các âm tiết
  thuộc thuật ngữ, chia cho số âm tiết thuật ngữ (lỗi chèn không quy được về thuật ngữ nên không tính).
- Bịa (hallucination) = tỉ lệ clip không lời có kết quả khác rỗng sau chuẩn hoá. Cắt nhầm = tỉ lệ câu có lời mà kết quả chưa lọc khác rỗng
  nhưng bị bộ lọc xoá thành rỗng.
- Bộ lọc (ngưỡng khởi điểm, Claude chọn, chưa tinh chỉnh): bỏ segment khi `no_speech_prob > 0,6` **và** `avg_logprob < -1,0`, hoặc
  `compression_ratio > 2,4`; bỏ segment chứa cụm trong blocklist đã chuẩn hoá (5 cụm định sẵn từ trước khi chạy, không chỉnh theo kết quả này: "hãy subscribe cho kênh", "cảm ơn các bạn đã theo dõi",
  "đăng ký kênh", "hẹn gặp lại các bạn trong video", "cảm ơn các bạn đã xem video"); bỏ kết quả chỉ có 1 âm tiết khi âm thanh < 0,6 s
  (không câu nào trong bộ này ngắn đến vậy, nhỏ nhất 1 s, nên luật cuối chưa được thử).
- Điều kiện: `noisy` = trộn nhiễu MUSAN ở SNR 5 và 10 dB xen kẽ; `badmic` = băng thông 300-3400 Hz rồi mp3 32 kbps.
- Chế độ `vocab` trên ViMedCSS = **oracle vocab**: danh sách thuật ngữ lấy từ chính các nhãn `en_spans` của bộ test, nên là cận trên không thực tế.
  {P['oracle_unique_terms']} thuật ngữ khác nhau ({P['oracle_term_occurrences']} lần xuất hiện) không vừa giới hạn 224 token của Groq, nên prompt
  (câu tiếng Việt tự nhiên + danh sách) được điền theo thứ tự tần suất giảm dần đến {P['oracle_prompt_tokens']} token (đếm bằng tokenizer Whisper):
  chứa {len(P['oracle_terms_in_prompt'])}/{P['oracle_unique_terms']} thuật ngữ, phủ {P['oracle_occurrences_covered']}/{P['oracle_term_occurrences']} lần xuất hiện.
  Vì vậy bảng code-switch tách độ đúng theo thuật ngữ trong/ngoài prompt. Prompt là một danh sách chung cho mọi câu (không theo từng câu).
- Trên clip không lời, chế độ `vocab` dùng prompt IT cố định ({P['it_prompt_tokens']} token): `{P['it_prompt']}`
- Chi phí: giá công bố của Groq tại console.groq.com/docs/speech-to-text ngày {d}: turbo 0,04 USD/giờ, large-v3 0,111 USD/giờ,
  tối thiểu 10 s mỗi request. Độ trễ đo từ mạng tại Việt Nam, tuần tự (một request tại một thời điểm), chỉ tính lần gọi thành công cuối
  (không gồm thời gian chờ sau 429).

## Kết quả ViMedCSS: WER và CER

Ngoặc vuông là CI 95% của WER chưa lọc. {n_speech} câu mỗi điều kiện, nên chỉ chênh lệch lớn mới đáng tin.

{t_wer}

### Chênh lệch ghép cặp (WER chưa lọc)

{t_delta}

## Kết quả ViMedCSS: thuật ngữ code-switch (chưa lọc)

{t_cs}

## Bịa trên clip không lời

{t_hal}

Ví dụ kết quả còn lại sau lọc (đầu ra của model trên nhiễu): {', '.join('"' + e + '"' for e in sorted({e for r in order for e in runs[r]['nonspeech/clean']['examples_after_filter']})[:3])}.

## Bộ lọc: cắt nhầm trên câu có lời

Mỗi ô: tỉ lệ câu bị xoá thành rỗng / tỉ lệ câu bị đổi chữ / tỉ lệ câu rỗng sẵn từ model.

{t_fd}

## Độ trễ (p50 / p95, giây)

Chỉ so trong cùng nơi chạy (Groq, từ Việt Nam). Không so với Kaggle hay Azure.

{t_lat}

## Chi phí

{t_cost}

Tổng ước tính cho cả lượt: **${total:.4f}**, dưới trần 3 USD. Cột USD/giờ cao hơn giá niêm yết vì luật 10 s mỗi request: câu trung bình khoảng 8 s.

## Cảnh báo

1. **Cỡ mẫu**: {n_speech} câu và {n_ns} clip không lời. CI WER rộng vài điểm phần trăm; chênh lệch nhỏ hơn CI không có ý nghĩa. Tỉ lệ bịa trên {n_ns} clip
   có độ phân giải khoảng 2,5 điểm mỗi clip.
2. **Miền y khoa là đại diện cho thuật ngữ IT**: câu ViMedCSS là bài nói y khoa pha tiếng Anh, không phải phỏng vấn IT. Không suy ra trực tiếp
   độ đúng với FastAPI, PostgreSQL, JOIN.
3. **Oracle vocab**: kết quả `vocab` trên ViMedCSS là cận trên, vì prompt được xây từ chính đáp án của bộ test (đã phủ khoảng
   {100 * P['oracle_occurrences_covered'] / P['oracle_term_occurrences']:.0f}% lần xuất hiện). Trong thực tế, danh sách từ JD sẽ không phủ hết và sẽ có từ gây nhiễu.
4. **GigaSpeech 2 vắng mặt** (xem trên): chưa có số trên tiếng Việt hội thoại tổng quát và chưa có kiểm tra tác hại của prompt IT trên lời nói không liên quan.
5. **Rủi ro rò rỉ dữ liệu huấn luyện**: ViMedCSS công bố năm 2026, nhưng nguồn là video YouTube; không loại trừ được việc Whisper đã thấy âm thanh tương tự.
6. **Nhiễu MUSAN chưa nghe từng file**: một clip "không lời" có thể chứa tiếng người và làm tăng tỉ lệ bịa. Không có clip tiếng gõ phím (MUSAN không có nhãn theo file).
7. **Ngưỡng bộ lọc là điểm khởi đầu**, chưa tinh chỉnh; Groq trả `no_speech_prob`/`avg_logprob` theo segment và một số kết quả chỉ có một segment bao cả câu.
8. **Độ trễ** chỉ so được giữa hai model Groq trong cùng lượt này, từ mạng tại Việt Nam, tuần tự và có giãn cách ~3,2 s giữa các request
   (giới hạn 20 request/phút của gói miễn phí); không dùng để so với PhoWhisper/Azure.
9. Số liệu gắn với phiên bản model Groq phục vụ ngày {d} (`whisper-large-v3-turbo`, `whisper-large-v3`); Groq có thể đổi checkpoint phía sau tên model mà không báo.
10. **Chữ số**: STT viết số bằng chữ bị tính lỗi so với bản chuẩn (xem "Cách đo"); WER có thể cao hơn thực tế ở những câu có số.
""")
    return "\n".join(sec)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--date", default=date.today().isoformat())
    ap.add_argument("--notes", type=Path, default=None)
    ap.add_argument("--scores", type=Path, default=STT_DIR / "runs" / "scores.json")
    args = ap.parse_args()
    scores = json.loads(args.scores.read_text())
    notes = "\n\n" + args.notes.read_text().strip() if args.notes else ""
    DOC_DIR.mkdir(parents=True, exist_ok=True)
    out = DOC_DIR / f"ket-qua-{args.date}.md"
    out.write_text(build(scores, args.date, notes))
    print(out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
