"""Render the Markdown benchmark report (Vietnamese) from runs/scores.json.

Usage: python report.py [--date YYYY-MM-DD]
Every number in the report is computed here or in score.py from runs/ and the local manifest. The only hand-written
prose is HAND_NOTES, which must contain no digits (enforced by a test). The report holds aggregate numbers only
(no bulk transcripts): ViMedCSS asks to verify redistribution rights.
"""
import argparse
import json
import sys
from datetime import date
from pathlib import Path

import numpy as np

import prepare
import run_groq
import score

STT_DIR = Path(__file__).resolve().parent
DOC_DIR = STT_DIR.parents[1] / "__document__" / "stt-benchmark"
RUN_ORDER = ["groq-turbo-plain", "groq-turbo-vocab", "groq-v3-plain", "groq-v3-vocab"]
CONDS = ["clean", "noisy", "badmic"]
PRICE = {cfg: price for cfg, (_, price) in run_groq.CONFIGS.items()}

# Hand-written analyst notes. No numbers allowed here (test_report_notes_have_no_digits): figures live in the generated
# summary above it.
HAND_NOTES = [
    "Kết luận chỉ đúng cho một bộ miền y khoa, cỡ mẫu nhỏ, và chưa có bộ GigaSpeech; chưa đủ để chọn cấu hình cho VoxHire.",
    "Hiệu quả của bộ lọc trên clip không lời phụ thuộc chủ yếu vào blocklist (xem cột luật bị kích hoạt ở bảng bịa): "
    "cụm bịa mới không nằm trong blocklist thì lọt qua.",
    "Prompt IT cố định có thể khiến model bịa ra câu nhắc lại nội dung prompt trên nhiễu hoặc im lặng; trong phỏng vấn thật, "
    "cần cổng im lặng ở phía trước (VAD hoặc ngưỡng năng lượng) thay vì chỉ lọc sau.",
    "Độ đúng thuật ngữ và CS-WER là cận dưới của khả năng nhận đúng thuật ngữ, vì chính tả của người chú thích có thể khác "
    "chính tả của model (ví dụ `methionin` và `methionine`).",
    "Vocab cần đo riêng cho từng model: cùng một prompt có thể giúp một model và làm hại model kia.",
]


def fmt(x, d=1, sign=False) -> str:
    """Number with a decimal comma."""
    s = f"{x:+.{d}f}" if sign else f"{x:.{d}f}"
    return s.replace(".", ",")


def pct(x, d=1) -> str:
    return "n/a" if x is None else fmt(100 * x, d) + "%"


def pts(x) -> str:
    return fmt(100 * x, 1, sign=True) + " điểm"


def rng(vals, f=pct) -> str:
    lo, hi = min(vals), max(vals)
    return f(lo) if f(lo) == f(hi) else f"{f(lo)} đến {f(hi)}"


def table(header: list[str], rows: list[list[str]]) -> str:
    out = ["| " + " | ".join(header) + " |", "|" + "|".join("---" for _ in header) + "|"]
    out += ["| " + " | ".join(r) + " |" for r in rows]
    return "\n".join(out)


def label(run: str) -> str:
    cfg, mode = run.rsplit("-", 1)
    return f"`{cfg}` / {mode}"


def build(scores: dict, d: str) -> tuple[str, list[str]]:
    """Return (markdown, warnings)."""
    runs = {k: v for k, v in scores["runs"].items() if k in RUN_ORDER}
    order = [r for r in RUN_ORDER if r in runs]
    P, F = scores["prompts"], scores["facts"]
    warnings: list[str] = []
    V = lambda r, c: runs[r][f"vimedcss/{c}"]  # noqa: E731
    NS = lambda r: runs[r]["nonspeech/clean"]  # noqa: E731
    n_speech, n_ns = V(order[0], "clean")["n"], NS(order[0])["n"]

    # ----- paired deltas (also feed the summary) -----
    def arrs(run, c):
        s = V(run, c)["raw"]
        return np.array(s["err"]), np.array(s["n_words"]), s["ids"]

    deltas = []  # (key, description, cond, point, lo, hi)

    def add_delta(key, desc, run_a, run_b, c):
        ea, n, ida = arrs(run_a, c)
        eb, _, idb = arrs(run_b, c)
        if ida != idb:
            warnings.append(f"Bỏ so sánh `{desc}` ({c}): danh sách id của hai lượt chạy khác nhau, không ghép cặp được.")
            return
        pt, lo, hi = score.paired_delta_ci(ea, eb, n)
        deltas.append((key, desc, c, pt, lo, hi))

    for cfg in ("groq-turbo", "groq-v3"):
        if f"{cfg}-plain" in runs and f"{cfg}-vocab" in runs:
            for c in CONDS:
                add_delta(("vocab", cfg), f"`{cfg}`: vocab trừ plain", f"{cfg}-plain", f"{cfg}-vocab", c)
    for mode in ("plain", "vocab"):
        if f"groq-turbo-{mode}" in runs and f"groq-v3-{mode}" in runs:
            for c in CONDS:
                add_delta(("model", mode), f"{mode}: v3 trừ turbo", f"groq-turbo-{mode}", f"groq-v3-{mode}", c)

    def clear(lo, hi):
        return lo > 0 or hi < 0

    def dsel(key):
        return [x for x in deltas if x[0] == key]

    def dtxt(x):
        return f"{pts(x[3])} (CI 95% {fmt(100 * x[4], 1, True)}; {fmt(100 * x[5], 1, True)}; {'rõ' if clear(x[4], x[5]) else 'không rõ'})"

    t_delta = table(["So sánh (WER, chưa lọc)", "Điều kiện", "Chênh lệch", "CI 95% ghép cặp", "Khác biệt rõ (CI không chứa 0)"],
                    [[x[1], x[2], pts(x[3]), f"[{fmt(100 * x[4], 1, True)}; {fmt(100 * x[5], 1, True)}]",
                      "có" if clear(x[4], x[5]) else "không"] for x in deltas])

    # ----- tables -----
    rows = []
    for r in order:
        row = [label(r)]
        for c in CONDS:
            raw, flt = V(r, c)["raw"], V(r, c)["filt"]
            row += [f"{pct(raw['wer'])} [{pct(raw['wer_ci'][0])}-{pct(raw['wer_ci'][1])}]", pct(flt["wer"]), pct(raw["cer"])]
        rows.append(row)
    t_wer = table(["Cấu hình / chế độ"] + [h for c in CONDS for h in (f"{c} WER (CI 95%)", f"{c} WER sau lọc", f"{c} CER")], rows)

    rows = []
    for r in order:
        for c in CONDS:
            s = V(r, c)["raw"]
            rows.append([label(r), c, pct(s["cs_wer"]), pct(s["term_acc"]), str(s["terms"]),
                         f"{pct(s['term_acc_covered'])} (n={s['terms_covered']})",
                         f"{pct(s['term_acc_uncovered'])} (n={s['terms_uncovered']})"])
    t_cs = table(["Cấu hình / chế độ", "Điều kiện", "CS-WER", "Độ đúng thuật ngữ", "Số thuật ngữ",
                  "Đúng: thuật ngữ nằm trong prompt vocab", "Đúng: thuật ngữ ngoài prompt"], rows)

    rows = []
    for r in order:
        s = NS(r)
        det = "; ".join(f"{k}: {v['raw']}→{v['filt']}/{v['n']}" for k, v in sorted(s["by_kind"].items()))
        why = ", ".join(f"{k} {v}" for k, v in sorted(s["drop_reasons"].items())) or "không có"
        rows.append([label(r), f"{pct(s['halluc_raw'])} ({round(s['halluc_raw'] * s['n'])}/{s['n']})",
                     f"{pct(s['halluc_filt'])} ({round(s['halluc_filt'] * s['n'])}/{s['n']})", det, why,
                     f"{fmt(s['max_no_speech_prob'], 2)} / {fmt(s['min_avg_logprob'], 2)}"])
    t_hal = table(["Cấu hình / chế độ", "Bịa trước lọc", "Bịa sau lọc", "Theo loại clip (trước→sau lọc / số clip)",
                   "Segment bị bỏ theo luật (số segment)", "no_speech_prob lớn nhất / avg_logprob nhỏ nhất"], rows)

    rows = []
    for r in order:
        row = [label(r)]
        for c in CONDS:
            s = V(r, c)
            row.append(f"{pct(s['false_drop'])} ({round(s['false_drop'] * s['n'])}, trong đó {s['false_drop_good']} đúng phần lớn) / "
                       f"{pct(s['filter_changed'])} / {pct(s['raw']['empty'])}")
        rows.append(row)
    t_fd = table(["Cấu hình / chế độ"] + [f"{c}: cắt nhầm / lọc có đổi chữ / rỗng sẵn" for c in CONDS], rows)

    rows = [[label(r)] + [f"{fmt(V(r, c)['latency_p50'], 2)} / {fmt(V(r, c)['latency_p95'], 2)}" for c in CONDS]
            + [f"{fmt(NS(r)['latency_p50'], 2)} / {fmt(NS(r)['latency_p95'], 2)}"] for r in order]
    t_lat = table(["Cấu hình / chế độ"] + [f"ViMedCSS {c} (s)" for c in CONDS] + ["Không lời (s)"], rows)

    def cost(r):
        return runs[r]["billed_s"] / 3600 * PRICE[r.rsplit("-", 1)[0]]

    rows = [[label(r), str(runs[r]["requests"]), str(runs[r]["errors"]), fmt(runs[r]["audio_s"], 0), fmt(runs[r]["billed_s"], 0),
             f"${fmt(cost(r), 4)}", f"${fmt(PRICE[r.rsplit('-', 1)[0]] * runs[r]['billed_s'] / runs[r]['audio_s'], 3)}",
             str(runs[r]["retries_429"])] for r in order]
    total = sum(cost(r) for r in order)
    t_cost = table(["Cấu hình / chế độ", "Request", "Lỗi", "Giây âm thanh",
                    f"Giây tính phí (tối thiểu {fmt(run_groq.MIN_BILLED_S, 0)} s/request)", "Chi phí ước tính",
                    "USD / giờ âm thanh (đã tính luật tối thiểu)", "Số lần 429"], rows)
    avg_req_s = sum(runs[r]["audio_s"] for r in order) / sum(runs[r]["requests"] for r in order)

    # ----- generated summary: every number comes from the data above -----
    plain_runs = [r for r in order if r.endswith("plain")]
    vocab_runs = [r for r in order if r.endswith("vocab")]
    S = []
    best = {c: min(order, key=lambda r: V(r, c)["raw"]["wer"]) for c in CONDS}
    S.append("**Model (plain)**: " + "; ".join(
        f"{c}: turbo {pct(V('groq-turbo-plain', c)['raw']['wer'])}, v3 {pct(V('groq-v3-plain', c)['raw']['wer'])}, "
        f"v3 trừ turbo {dtxt(x)}" for c, x in zip(CONDS, dsel(("model", "plain")))) + ". WER thấp nhất mỗi điều kiện: "
        + "; ".join(f"{c}: {label(best[c])} ({pct(V(best[c], c)['raw']['wer'])})" for c in CONDS) + ".")
    S.append("**Vocab (oracle, chỉ phủ " + f"{P['oracle_occurrences_covered']}/{P['oracle_term_occurrences']} lần xuất hiện)**: "
             + " ".join(
        f"`{cfg}`: độ đúng thuật ngữ plain→vocab " + ", ".join(
            f"{c} {pct(V(cfg + '-plain', c)['raw']['term_acc'])}→{pct(V(cfg + '-vocab', c)['raw']['term_acc'])}" for c in CONDS)
        + "; chênh lệch WER vocab trừ plain " + ", ".join(f"{x[2]} {dtxt(x)}" for x in dsel(("vocab", cfg)))
        + "; số từ bị xoá (D) plain→vocab " + ", ".join(
            f"{c} {V(cfg + '-plain', c)['raw_errors']['D']}→{V(cfg + '-vocab', c)['raw_errors']['D']}" for c in CONDS)
        + "; số câu để lọt cụm \"thuật ngữ\" của prompt vào kết quả (vocab, tổng ba điều kiện) "
        + str(sum(V(cfg + "-vocab", c)["prompt_leak"] for c in CONDS)) + " (plain: "
        + str(sum(V(cfg + "-plain", c)["prompt_leak"] for c in CONDS)) + ")." for cfg in ("groq-turbo", "groq-v3")))
    S.append(f"**Thuật ngữ code-switch (chưa lọc, mọi cấu hình và điều kiện)**: độ đúng thuật ngữ plain "
             f"{rng([V(r, c)['raw']['term_acc'] for r in plain_runs for c in CONDS])}, vocab "
             f"{rng([V(r, c)['raw']['term_acc'] for r in vocab_runs for c in CONDS])}; CS-WER plain "
             f"{rng([V(r, c)['raw']['cs_wer'] for r in plain_runs for c in CONDS])}, vocab "
             f"{rng([V(r, c)['raw']['cs_wer'] for r in vocab_runs for c in CONDS])}. "
             f"Mẫu số là {V(order[0], 'clean')['raw']['terms']} thuật ngữ, nên một tỉ lệ có khoảng tin cậy 95% rộng khoảng "
             f"±{fmt(100 * 1.96 * 0.5 / V(order[0], 'clean')['raw']['terms'] ** 0.5, 0)} điểm (xấp xỉ nhị thức ở 50%; "
             f"chưa tính CI cho từng chênh lệch).")
    ex = sorted({e for r in vocab_runs for e in NS(r)["examples_after_filter"]})[:3]
    S.append("**Bịa trên clip không lời**: trước lọc " + f"plain {rng([NS(r)['halluc_raw'] for r in plain_runs])}, "
             f"vocab {rng([NS(r)['halluc_raw'] for r in vocab_runs])}; sau lọc plain "
             f"{rng([NS(r)['halluc_filt'] for r in plain_runs])}, vocab {rng([NS(r)['halluc_filt'] for r in vocab_runs])}. "
             "Segment bị bỏ theo luật (tổng các lượt plain): "
             + ", ".join(f"{k} {sum(NS(r)['drop_reasons'].get(k, 0) for r in plain_runs)}" for k in ("blocklist", "no_speech", "compression"))
             + "; (tổng các lượt vocab): "
             + ", ".join(f"{k} {sum(NS(r)['drop_reasons'].get(k, 0) for r in vocab_runs)}" for k in ("blocklist", "no_speech", "compression"))
             + ". `no_speech_prob` lớn nhất: " + ", ".join(f"{label(r)} {fmt(NS(r)['max_no_speech_prob'], 2)}" for r in order)
             + (". Ví dụ còn lại sau lọc ở các lượt vocab: " + ", ".join(f'"{e}"' for e in ex) if ex else "") + ".")
    all_fd = [V(r, c)["false_drop"] for r in order for c in CONDS]
    distinct = {r: len({i for c in CONDS for i in V(r, c)["false_drop_ref_ids"]}) for r in order}
    wer_gap = max(abs(V(r, c)["raw"]["wer"] - V(r, c)["filt"]["wer"]) for r in order for c in CONDS)
    S.append(f"**Cắt nhầm**: {rng(all_fd)} số câu có lời bị xoá thành rỗng; số câu khác nhau bị xoá ở từng lượt: "
             + ", ".join(f"{label(r)} {distinct[r]}" for r in order) + f"; tổng số lần xoá mà kết quả trước lọc vẫn đúng phần lớn "
             f"(WER câu tối đa 50%): {sum(V(r, c)['false_drop_good'] for r in order for c in CONDS)}. "
             f"Chênh lệch WER trước và sau lọc lớn nhất: {fmt(100 * wer_gap, 1)} điểm.")
    lat = lambda cfg, k: [x[k] for r in order if r.startswith(cfg) for x in [V(r, c) for c in CONDS] + [NS(r)]]  # noqa: E731
    S.append("**Độ trễ** (Groq, từ Việt Nam): p50 " + "; ".join(
        f"`{cfg}` {rng(lat(cfg, 'latency_p50'), lambda v: fmt(v, 2) + ' s')}" for cfg in ("groq-turbo", "groq-v3"))
        + "; p95 lớn nhất " + "; ".join(f"`{cfg}` {fmt(max(lat(cfg, 'latency_p95')), 2)} s" for cfg in ("groq-turbo", "groq-v3")) + ".")
    S.append(f"**Chi phí**: tổng ước tính ${fmt(total, 2)} cho {sum(runs[r]['requests'] for r in order)} request, "
             + "; ".join(f"`{cfg}` ${fmt(PRICE[cfg] * runs[cfg + '-plain']['billed_s'] / runs[cfg + '-plain']['audio_s'], 3)} mỗi giờ âm thanh"
                         for cfg in ("groq-turbo", "groq-v3")) + f" (đã tính luật tối thiểu {fmt(run_groq.MIN_BILLED_S, 0)} s/request).")
    summary = "\n".join(f"{i}. {s}" for i, s in enumerate(S, 1))
    notes = "\n".join(f"- {n}" for n in HAND_NOTES)

    kinds = NS(order[0])["by_kind"]
    k = lambda name: kinds.get(name, {}).get("n", 0)  # noqa: E731
    widths = [100 * (V(r, c)["raw"]["wer_ci"][1] - V(r, c)["raw"]["wer_ci"][0]) for r in order for c in CONDS]
    warn_md = ("\n".join(f"> CẢNH BÁO: {w}" for w in warnings) + "\n\n") if warnings else ""

    md = f"""# Kết quả benchmark STT tiếng Việt: Groq Whisper ({d})

Một lượt chạy duy nhất ngày {d}, chỉ so sánh các số trong báo cáo này với nhau. Mã nguồn: `ai-services/evaluation/stt/`
(`prepare.py`, `run_groq.py`, `score.py`, `report.py`). Phạm vi lượt này: **Groq** (`whisper-large-v3-turbo`, `whisper-large-v3`),
hai chế độ `plain` và `vocab`. Các cấu hình tự host trên Kaggle (PhoWhisper-large, Whisper large-v3 CT2) và Azure chưa chạy.

{warn_md}## Tóm tắt (sinh tự động từ số liệu)

Mọi con số dưới đây do `score.py` và `report.py` tính từ `runs/` và manifest cục bộ.

{summary}

### Ghi chú phân tích (viết tay, không chứa số liệu)

{notes}

## Phạm vi dữ liệu

| Bộ | Nguồn | License | Đã dùng |
|---|---|---|---|
| ViMedCSS (test) | HF `tensorxt/ViMedCSS` (arXiv 2602.12911) | CC-BY-4.0 theo dataset card; card yêu cầu tự kiểm tra quyền sử dụng, âm thanh gốc từ YouTube, dùng cho nghiên cứu | {F['speech_utts']} câu × {len(CONDS)} điều kiện (clean, noisy, badmic), {fmt(F['speech_minutes'], 2)} phút mỗi điều kiện |
| Clip không lời | Tự tạo: {k('silence_digital')} im lặng số, {k('silence_hiss')} nhiễu trắng -60 dBFS, {k('musan_noise')} clip nhiễu MUSAN | MUSAN: CC BY 4.0 (bản mirror HF `corypaik/musan`) | {F['nonspeech_clips']} clip, {fmt(F['nonspeech_minutes'], 1)} phút |
| GigaSpeech 2 (vi, test) | HF `speechcolab/gigaspeech2` | Gated (form + HF_TOKEN); điều khoản chỉ cho nghiên cứu/giáo dục phi thương mại, áp dụng cả cho nhân viên của công ty vì lợi nhuận | **Không có**: chưa có quyền truy cập |

**GigaSpeech 2 không nằm trong báo cáo này.** Bộ này bị gated, môi trường chạy không có HF_TOKEN và chưa kiểm tra điều khoản
phi thương mại so với tư cách công ty của the company. Hệ quả: toàn bộ số WER/CS-WER đến từ một bộ duy nhất, **miền y khoa**
(không phải IT, không phải hội thoại tự nhiên), và chưa có phép thử "prompt IT cố định có làm hại câu không liên quan không"
trên lời nói thật. Khi có quyền truy cập: chạy `prepare.py --sets gigaspeech2`, bổ sung một nhánh cho tập mới trong `score_run`
(hiện `score.py` chỉ chấm hai tập `vimedcss` và `nonspeech`), rồi chạy lại các lượt.

## Cách đo

- Tham số gọi: `language=vi`, `temperature=0`, `response_format=verbose_json`. Chuẩn hoá chấm điểm: một hàm `normalize` cho mọi hệ thống
  (NFC, chữ thường, bỏ dấu câu, giữ dấu thanh, tách theo khoảng trắng). **Chữ số được giữ nguyên và số thập phân bị tách**
  (`0,98` thành `0 98`), nên khi STT viết số bằng chữ ("không phẩy chín tám") thì tính là lỗi dù đọc đúng.
- WER/CER gộp theo toàn bộ câu (tổng lỗi / tổng từ). CI 95% bằng bootstrap theo câu ({score.BOOTSTRAP_ITERS} lần, seed {score.BOOTSTRAP_SEED}, Claude chọn).
  So sánh hai cấu hình dùng bootstrap ghép cặp trên cùng các câu.
- **Nhãn code-switch (`en_spans`) do người chú thích ViMedCSS đánh dấu**: gồm cả từ mượn, phiên âm và tên riêng, không chỉ tiếng Anh thuần.
  *Độ đúng thuật ngữ* = tỉ lệ thuật ngữ xuất hiện đủ và liền nhau (sau chuẩn hoá) trong kết quả. *CS-WER* = lỗi thay thế/xoá trên các âm tiết
  thuộc thuật ngữ, chia cho số âm tiết thuật ngữ (lỗi chèn không quy được về thuật ngữ nên không tính).
  *Câu để lọt cụm "thuật ngữ"* = kết quả chứa cụm "thuật ngữ" (từ phần mở đầu của prompt oracle) mà câu chuẩn không chứa.
- Bịa (hallucination) = tỉ lệ clip không lời có kết quả khác rỗng sau chuẩn hoá. Cắt nhầm = tỉ lệ câu có lời mà kết quả chưa lọc khác rỗng
  nhưng bị bộ lọc xoá thành rỗng.
- Bộ lọc (ngưỡng khởi điểm, Claude chọn, chưa tinh chỉnh): bỏ segment khi `no_speech_prob > {fmt(score.NO_SPEECH_PROB_MAX, 1)}` **và** `avg_logprob < {fmt(score.AVG_LOGPROB_MIN, 1)}`, hoặc
  `compression_ratio > {fmt(score.COMPRESSION_RATIO_MAX, 1)}`; bỏ segment chứa cụm trong blocklist đã chuẩn hoá ({len(score.BLOCKLIST)} cụm định sẵn từ trước khi chạy, không chỉnh theo kết quả này:
  "hãy subscribe cho kênh", "cảm ơn các bạn đã theo dõi", "đăng ký kênh", "hẹn gặp lại các bạn trong video", "cảm ơn các bạn đã xem video"); bỏ kết quả chỉ có 1 âm tiết khi âm thanh < {fmt(score.SHORT_AUDIO_S, 1)} s
  (clip ngắn nhất trong bộ này dài {fmt(F['min_clip_s'], 1)} s, nên luật cuối chưa được thử).
- Điều kiện: `noisy` = trộn nhiễu MUSAN ở SNR {" và ".join(str(x) for x in prepare.SNRS)} dB xen kẽ; `badmic` = băng thông 300-3400 Hz rồi mp3 32 kbps.
- Chế độ `vocab` trên ViMedCSS = **oracle vocab**: danh sách thuật ngữ lấy từ chính các nhãn `en_spans` của bộ test, nên là cận trên không thực tế.
  {P['oracle_unique_terms']} thuật ngữ khác nhau ({P['oracle_term_occurrences']} lần xuất hiện) không vừa giới hạn {run_groq.PROMPT_TOKEN_LIMIT} token của Groq, nên prompt
  (câu tiếng Việt tự nhiên + danh sách) được điền theo thứ tự tần suất giảm dần đến {P['oracle_prompt_tokens']} token (đếm bằng tokenizer Whisper, ngân sách {P['token_budget']}):
  chứa {len(P['oracle_terms_in_prompt'])}/{P['oracle_unique_terms']} thuật ngữ, phủ {P['oracle_occurrences_covered']}/{P['oracle_term_occurrences']} lần xuất hiện.
  Vì vậy bảng code-switch tách độ đúng theo thuật ngữ trong/ngoài prompt. Prompt là một danh sách chung cho mọi câu (không theo từng câu).
- Trên clip không lời, chế độ `vocab` dùng prompt IT cố định ({P['it_prompt_tokens']} token): `{P['it_prompt']}`
- Chi phí: giá công bố của Groq tại console.groq.com/docs/speech-to-text ngày {d}: """ + ", ".join(
        f"`{cfg}` {fmt(p, 3)} USD/giờ" for cfg, p in PRICE.items()) + f""",
  tối thiểu {fmt(run_groq.MIN_BILLED_S, 0)} s mỗi request. Độ trễ đo từ mạng tại Việt Nam, tuần tự (một request tại một thời điểm), chỉ tính lần gọi thành công cuối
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

## Bộ lọc: cắt nhầm trên câu có lời

Mỗi ô: tỉ lệ câu bị xoá thành rỗng (số câu) / tỉ lệ câu bị đổi chữ / tỉ lệ câu rỗng sẵn từ model.

{t_fd}

## Độ trễ (p50 / p95, giây)

Chỉ so trong cùng nơi chạy (Groq, từ Việt Nam). Không so với Kaggle hay Azure.

{t_lat}

## Chi phí

{t_cost}

Tổng ước tính cho cả lượt: **${fmt(total, 4)}**, dưới trần ${fmt(run_groq.COST_CAP_USD, 0)}. Cột USD/giờ cao hơn giá niêm yết vì luật tối thiểu {fmt(run_groq.MIN_BILLED_S, 0)} s mỗi request: độ dài trung bình một request là {fmt(avg_req_s, 1)} s.

## Cảnh báo

1. **Cỡ mẫu**: {n_speech} câu và {n_ns} clip không lời. CI 95% của WER rộng {rng(widths, lambda v: fmt(v, 1))} điểm phần trăm; chênh lệch nhỏ hơn CI không có ý nghĩa. Tỉ lệ bịa trên {n_ns} clip
   có độ phân giải {fmt(100 / n_ns, 1)} điểm mỗi clip.
2. **Miền y khoa là đại diện cho thuật ngữ IT**: câu ViMedCSS là bài nói y khoa pha tiếng Anh, không phải phỏng vấn IT. Không suy ra trực tiếp
   độ đúng với FastAPI, PostgreSQL, JOIN.
3. **Oracle vocab**: kết quả `vocab` trên ViMedCSS là cận trên, vì prompt được xây từ chính đáp án của bộ test (đã phủ
   {fmt(100 * P['oracle_occurrences_covered'] / P['oracle_term_occurrences'], 0)}% lần xuất hiện). Trong thực tế, danh sách từ JD sẽ không phủ hết và sẽ có từ gây nhiễu.
4. **GigaSpeech 2 vắng mặt** (xem trên): chưa có số trên tiếng Việt hội thoại tổng quát và chưa có kiểm tra tác hại của prompt IT trên lời nói không liên quan.
5. **Rủi ro rò rỉ dữ liệu huấn luyện**: ViMedCSS có nguồn là video YouTube; không loại trừ được việc Whisper đã thấy âm thanh tương tự.
6. **Nhiễu MUSAN chưa nghe từng file**: một clip "không lời" có thể chứa tiếng người và làm tăng tỉ lệ bịa. Không có clip tiếng gõ phím (MUSAN không có nhãn theo file).
7. **Ngưỡng bộ lọc là điểm khởi đầu**, chưa tinh chỉnh; Groq trả `no_speech_prob`/`avg_logprob` theo segment và một số kết quả chỉ có một segment bao cả câu.
8. **Độ trễ** chỉ so được giữa hai model Groq trong cùng lượt này, từ mạng tại Việt Nam, tuần tự. Các request sau này có giãn cách {fmt(run_groq.MIN_INTERVAL_S, 1)} s
   (giới hạn số request mỗi phút của gói miễn phí); **phần đầu của lượt `groq-turbo` / plain chạy trước khi thêm giãn cách** (bị 429 nhiều hơn), rồi được chạy tiếp
   từ phần đã xong. Độ trễ chỉ tính lần gọi thành công nên ảnh hưởng không đáng kể, nhưng đây là khác biệt về cách chạy. Không dùng để so với PhoWhisper/Azure.
9. Số liệu gắn với phiên bản model Groq phục vụ ngày {d} (`whisper-large-v3-turbo`, `whisper-large-v3`); Groq có thể đổi checkpoint phía sau tên model mà không báo.
10. **Chữ số**: STT viết số bằng chữ bị tính lỗi so với bản chuẩn (xem "Cách đo"); WER có thể cao hơn thực tế ở những câu có số.
11. **So sánh nhiều lần**: {len(deltas)} khoảng tin cậy ghép cặp ở bảng chênh lệch chưa được hiệu chỉnh cho so sánh nhiều lần; một số khoảng "rõ" có thể là ngẫu nhiên.
"""
    return md, warnings


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--date", default=date.today().isoformat())
    ap.add_argument("--scores", type=Path, default=STT_DIR / "runs" / "scores.json")
    args = ap.parse_args()
    scores = json.loads(args.scores.read_text())
    md, warnings = build(scores, args.date)
    for w in warnings:
        print(f"WARNING: {w}", file=sys.stderr)
    DOC_DIR.mkdir(parents=True, exist_ok=True)
    out = DOC_DIR / f"ket-qua-{args.date}.md"
    out.write_text(md)
    print(out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
