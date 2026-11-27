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
import run_azure
import run_groq
import score

STT_DIR = Path(__file__).resolve().parent
DOC_DIR = STT_DIR.parents[1] / "__document__" / "stt-benchmark"
CONFIG_ORDER = ["groq-turbo", "groq-v3", "fw-phowhisper-large", "fw-whisper-v3", "azure-vi"]  # unknown configs go last
MODES = run_groq.MODES  # plain, vocab (comma list), vocabnat (natural passage)
CONDS = ["clean", "noisy", "badmic"]
WHOLE_UTT_WER = 0.8  # (Claude chọn) an utterance with raw WER above this was replaced by (almost) entirely wrong text
PRICE = {cfg: price for cfg, (_, price) in run_groq.CONFIGS.items()}  # Groq USD per audio hour
HOSTS = {"groq": "Groq", "fw": "Kaggle T4", "azure": "Azure"}  # by config prefix; latency is only comparable within one host
HOST_NOTE = {
    "Groq": "từ Việt Nam, tuần tự một request tại một thời điểm, chỉ tính lần gọi thành công cuối",
    "Kaggle T4": "GPU T4 của gói miễn phí Kaggle, float16, tuần tự, tính từ lúc gọi `transcribe` đến khi đọc hết segment, không gồm đọc file",
    "Azure": "từ máy chạy script qua mạng, tuần tự từng clip, tính cả thời gian SDK đọc và gửi file",
}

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
    "Phần lớn câu có lời bị bộ lọc xoá có WER câu rất cao trước khi lọc, nhưng WER cao chỉ là tiêu chí mức sai, không chứng minh model bịa cả câu: "
    "có câu vẫn đúng ít nhất một nửa số từ trước khi bị xoá (xem số câu đó ở phần tóm tắt), tức lời nói thật bị cắt; "
    "tác động tập trung vào một vài clip tham chiếu lặp lại qua các điều kiện, nên không suy ra tỉ lệ cho dữ liệu khác.",
    "Blocklist xuất phát từ log production của model turbo, nên chỉ số sau lọc đầy đủ thiên về các kiểu bịa của turbo; "
    "cột sau lọc chỉ luật độ tin cậy là cách đo không phụ thuộc blocklist, và turbo gần như không cung cấp no_speech_prob dùng được, nên luật no_speech không hoạt động ở đó (luật compression vẫn có thể bắt).",
    "Độ đúng thuật ngữ chỉ đo recall: đọc cùng số thuật ngữ thừa (FP) và precision, vì prompt có thể khiến model chèn thuật ngữ không được nói.",
    "Một prompt tự nhiên kiểu bài giảng có thể khiến một model sinh câu kết video thay cho lời nói thật (đã thấy ở một model); "
    "cần đọc số câu bị thay gần như cả câu trước khi chọn prompt tự nhiên.",
    "Model cũng có thể chép lại chính đoạn văn prompt thay cho lời nói, chủ yếu ở phần cuối đoạn văn (đã thấy ở cả hai model Groq, nhiều hơn ở một model); "
    "số câu sao chép prompt chỉ bắt được việc chép nguyên một cụm bốn âm tiết liên tiếp trở lên, nên là cận dưới.",
    "Vocabnat dùng một khung câu chung cho mọi thuật ngữ, không khớp ngữ nghĩa từng thuật ngữ; đó là một cách viết prompt, không đại diện cho mọi cách.",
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
    if not vals:
        return "n/a"
    lo, hi = min(vals), max(vals)
    return f(lo) if f(lo) == f(hi) else f"{f(lo)} đến {f(hi)}"


def table(header: list[str], rows: list[list[str]]) -> str:
    out = ["| " + " | ".join(header) + " |", "|" + "|".join("---" for _ in header) + "|"]
    out += ["| " + " | ".join(r) + " |" for r in rows]
    return "\n".join(out)


def label(run: str) -> str:
    cfg, mode = run.rsplit("-", 1)
    return f"`{cfg}` / {mode}"


def cfg_of(run: str) -> str:
    return run.rsplit("-", 1)[0]


def host_of(run: str) -> str:
    prefix = cfg_of(run).split("-")[0]
    return HOSTS.get(prefix, prefix)


def run_order(names) -> list[str]:
    """Known configs in CONFIG_ORDER (plain before vocab), then any other config alphabetically."""
    names = set(names)
    cfgs = CONFIG_ORDER + sorted({cfg_of(n) for n in names} - set(CONFIG_ORDER))
    return [f"{c}-{m}" for c in cfgs for m in MODES if f"{c}-{m}" in names]


def run_cost(run: str, r: dict) -> float:
    """API cost in USD: Groq bills with its minimum per request, Azure per audio second, Kaggle is free-tier GPU time."""
    host = host_of(run)
    if host == "Groq":
        return r["billed_s"] / 3600 * PRICE[cfg_of(run)]
    if host == "Azure":
        return r["audio_s"] / 3600 * run_azure.AZURE_USD_PER_HOUR
    if host == "Kaggle T4":
        return 0.0  # GPU time on the free tier, no API cost
    raise ValueError(f"Chưa biết cách tính chi phí cho nơi chạy '{host}' (lượt {run}): thêm vào HOSTS và run_cost trong report.py.")


def build(scores: dict, d: str) -> tuple[str, list[str]]:
    """Return (markdown, warnings)."""
    P, F = scores["prompts"], scores["facts"]
    warnings: list[str] = []
    need = [f"vimedcss/{c}" for c in CONDS] + ["nonspeech/clean"]
    runs = {}
    for k, v in scores["runs"].items():  # a run cut short (no data for some group) is dropped, not allowed to crash the report
        gaps = [g for g in need if g not in v]
        if gaps:
            warnings.append(f"Bỏ lượt `{k}`: thiếu dữ liệu cho nhóm {', '.join(gaps)} (lượt chưa chạy xong?).")
        else:
            runs[k] = v
    exp_n = {**{f"vimedcss/{c}": F["speech_utts"] for c in CONDS}, "nonspeech/clean": F["nonspeech_clips"]}
    partial = {}  # run -> [(group, n, expected)]: a group whose n differs from the manifest (--limit, errors, duplicates)
    for k, v in runs.items():
        bad = [(g, v[g]["n"], exp_n[g]) for g in need if v[g]["n"] != exp_n[g]]
        if bad:
            partial[k] = bad
            warnings.append(f"Lượt `{k}` CHƯA ĐỦ: " + ", ".join(f"{g} có {n}/{e} câu" for g, n, e in bad) + f" ({v['errors']} bản ghi lỗi). "
                            "Vẫn hiện trong bảng (gắn nhãn CHƯA ĐỦ) nhưng bị loại khỏi \"WER thấp nhất\", khỏi tóm tắt và khỏi so sánh ghép cặp.")
    order = run_order(runs)
    full = [r for r in order if r not in partial]
    if not order:
        return f"# Kết quả benchmark STT tiếng Việt ({d})\n\nChưa có lượt chạy hợp lệ nào trong `runs/`.\n", warnings
    cfgs = [c for c in CONFIG_ORDER + sorted({cfg_of(r) for r in order} - set(CONFIG_ORDER)) if any(f"{c}-{m}" in runs for m in MODES)]
    fcfgs = [c for c in cfgs if any(f"{c}-{m}" in full for m in MODES)]  # configs with at least one complete run
    lab = lambda r: label(r) + (" (CHƯA ĐỦ)" if r in partial else "")  # noqa: E731
    has_nat = any(r.endswith("-vocabnat") for r in order) and bool(P.get("vocabnat_terms"))
    hosts = list(dict.fromkeys(host_of(r) for r in order))
    V = lambda r, c: runs[r][f"vimedcss/{c}"]  # noqa: E731
    NS = lambda r: runs[r]["nonspeech/clean"]  # noqa: E731
    n_speech, n_ns = F["speech_utts"], F["nonspeech_clips"]

    # ----- paired deltas (also feed the summary) -----
    def arrs(run, c):
        s = V(run, c)["raw"]
        return np.array(s["err"]), np.array(s["n_words"]), s["ids"]

    deltas = []  # (key, description, cond, point, lo, hi)

    def add_delta(key, desc, run_a, run_b, c):
        """WER(b) - WER(a), paired by utterance id (not by position); only the ids present in both runs are used."""
        ea, n, ida = arrs(run_a, c)
        eb, _, idb = arrs(run_b, c)
        da, db = dict(zip(ida, zip(ea, n))), dict(zip(idb, eb))
        common = [i for i in da if i in db]  # order of run A, so equal id lists give the same numbers as before
        if not common:
            warnings.append(f"Bỏ so sánh `{desc}` ({c}): hai lượt chạy không có id chung, không ghép cặp được.")
            return
        if len(common) < len(ida) or len(common) < len(idb):
            warnings.append(f"So sánh `{desc}` ({c}) chỉ ghép cặp trên giao của hai lượt: {len(common)} id chung "
                            f"(lượt A có {len(ida)} id, lượt B có {len(idb)} id).")
        pt, lo, hi = score.paired_delta_ci(np.array([da[i][0] for i in common]), np.array([db[i] for i in common]),
                                           np.array([da[i][1] for i in common]))
        deltas.append((key, desc, c, pt, lo, hi))

    fr = set(full)  # paired comparisons only between complete runs
    vocab_cfgs = [cfg for cfg in cfgs if f"{cfg}-plain" in fr and f"{cfg}-vocab" in fr]
    for cfg in vocab_cfgs:
        for c in CONDS:
            add_delta(("vocab", cfg), f"`{cfg}`: vocab trừ plain", f"{cfg}-plain", f"{cfg}-vocab", c)
    nat_plain_cfgs = [cfg for cfg in cfgs if f"{cfg}-plain" in fr and f"{cfg}-vocabnat" in fr]
    nat_list_cfgs = [cfg for cfg in cfgs if f"{cfg}-vocab" in fr and f"{cfg}-vocabnat" in fr]
    for cfg in nat_plain_cfgs:
        for c in CONDS:
            add_delta(("vocabnat", cfg), f"`{cfg}`: vocabnat trừ plain", f"{cfg}-plain", f"{cfg}-vocabnat", c)
    for cfg in nat_list_cfgs:
        for c in CONDS:
            add_delta(("vocabnat_list", cfg), f"`{cfg}`: vocabnat trừ vocab", f"{cfg}-vocab", f"{cfg}-vocabnat", c)
    for mode in MODES:
        if f"groq-turbo-{mode}" in fr and f"groq-v3-{mode}" in fr:
            for c in CONDS:
                add_delta(("model", mode), f"{mode}: v3 trừ turbo", f"groq-turbo-{mode}", f"groq-v3-{mode}", c)
    for mode in MODES:  # same model (Whisper large-v3), different host
        if f"fw-whisper-v3-{mode}" in fr and f"groq-v3-{mode}" in fr:
            for c in CONDS:
                add_delta(("host", mode), f"{mode}: `fw-whisper-v3` trừ `groq-v3` (cùng model, khác nơi chạy)",
                          f"groq-v3-{mode}", f"fw-whisper-v3-{mode}", c)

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
        row = [lab(r)]
        for c in CONDS:
            raw, flt = V(r, c)["raw"], V(r, c)["filt"]
            row += [f"{pct(raw['wer'])} [{pct(raw['wer_ci'][0])}-{pct(raw['wer_ci'][1])}]", pct(flt["wer"]), pct(raw["cer"])]
        rows.append(row)
    t_wer = table(["Cấu hình / chế độ"] + [h for c in CONDS for h in (f"{c} WER (CI 95%)", f"{c} WER sau lọc", f"{c} CER")], rows)

    fp = lambda r, c, k: V(r, c)["raw"]["term_fp"][k]  # noqa: E731
    rows = []
    for r in order:
        for c in CONDS:
            s = V(r, c)["raw"]
            rows.append([lab(r), c, pct(s["cs_wer"]), pct(s["term_acc"]), str(s["terms"]),
                         f"{pct(s['term_acc_covered'])} (n={s['terms_covered']})",
                         f"{pct(s['term_acc_uncovered'])} (n={s['terms_uncovered']})",
                         str(fp(r, c, "list")["fp"]), str(fp(r, c, "all")["fp"]), pct(fp(r, c, "all")["prec"])])
    t_cs = table(["Cấu hình / chế độ", "Điều kiện", "CS-WER", "Độ đúng thuật ngữ (recall)", "Số thuật ngữ",
                  "Đúng: thuật ngữ trong prompt của lượt (plain, vocab: danh sách; vocabnat: đoạn văn)", "Đúng: thuật ngữ ngoài prompt",
                  "FP thuật ngữ: trong danh sách prompt vocab", "FP thuật ngữ: mọi thuật ngữ oracle", "Precision thuật ngữ (mọi thuật ngữ oracle)"], rows)
    t_nat = ""
    if has_nat:  # same term set (the natural passage's terms) for every mode, so plain / vocab / vocabnat compare like for like
        rows = [[lab(r), c, f"{pct(V(r, c)['raw']['term_acc_nat'])} (n={V(r, c)['raw']['terms_nat']})", str(fp(r, c, "nat")["fp"]),
                 pct(fp(r, c, "nat")["prec"])] for r in order for c in CONDS]
        t_nat = table(["Cấu hình / chế độ", "Điều kiện", "Độ đúng thuật ngữ (recall) trên tập thuật ngữ của đoạn văn",
                       "FP thuật ngữ trong đoạn văn", "Precision thuật ngữ trong đoạn văn"], rows)

    rows = []
    for r in order:
        s = NS(r)
        det = "; ".join(f"{k}: {v['raw']}→{v['filt']}/{v['n']}" for k, v in sorted(s["by_kind"].items()))
        why = ", ".join(f"{k} {v}" for k, v in sorted(s["drop_reasons"].items())) or "không có"
        nsp = ("n/a (không có)" if runs[r]["seg_nsp_known"] == 0 else
               f"{pct(runs[r]['seg_nsp_pos'] / runs[r]['seg_total'])} ({runs[r]['seg_nsp_pos']}/{runs[r]['seg_total']})")
        rows.append([lab(r), f"{pct(s['halluc_raw'])} ({round(s['halluc_raw'] * s['n'])}/{s['n']})",
                     f"{pct(s['halluc_filt'])} ({round(s['halluc_filt'] * s['n'])}/{s['n']})",
                     f"{pct(s['halluc_conf'])} ({round(s['halluc_conf'] * s['n'])}/{s['n']})", det, why,
                     "n/a (không có)" if host_of(r) == "Azure" else f"{fmt(s['max_no_speech_prob'], 2)} / {fmt(s['min_avg_logprob'], 2)}", nsp])
    t_hal = table(["Cấu hình / chế độ", "Bịa trước lọc", "Bịa sau lọc (bộ lọc đầy đủ)", "Bịa sau lọc (chỉ luật độ tin cậy)",
                   "Theo loại clip (trước→sau lọc / số clip)", "Segment bị bỏ theo luật (số segment)",
                   "no_speech_prob lớn nhất / avg_logprob nhỏ nhất", "Segment có no_speech_prob > 0 (mọi clip)"], rows)

    rows = []
    for r in order:
        row = [lab(r)]
        for c in CONDS:
            s = V(r, c)
            row.append(f"{pct(s['false_drop'])} ({round(s['false_drop'] * s['n'])}: ảo giác {s['false_drop_halluc']}, cắt nhầm thật {s['false_drop_good']}) / "
                       f"{pct(s['filter_changed'])} / {pct(s['raw']['empty'])}")
        rows.append(row)
    t_fd = table(["Cấu hình / chế độ"] + [f"{c}: bị xoá thành rỗng (ảo giác trên câu có lời bị lọc bắt; cắt nhầm thật) / lọc có đổi chữ / rỗng sẵn" for c in CONDS], rows)

    def distinct(r, key):  # distinct reference clips over the three conditions
        return len({i for c in CONDS for i in V(r, c)[key]})

    t_fd2 = table(["Cấu hình / chế độ", "Ảo giác trên câu có lời bị lọc bắt (số clip tham chiếu khác nhau)", "Cắt nhầm thật (số clip tham chiếu khác nhau)",
                   "Tổng clip tham chiếu khác nhau bị xoá"],
                  [[lab(r), str(distinct(r, "false_drop_halluc_ref_ids")), str(distinct(r, "false_drop_good_ref_ids")),
                    str(distinct(r, "false_drop_ref_ids"))] for r in order])

    t_lat = []  # latency is only comparable within one host: one table and one heading per host
    for h in hosts:
        rows = [[lab(r)] + [f"{fmt(V(r, c)['latency_p50'], 2)} / {fmt(V(r, c)['latency_p95'], 2)}" for c in CONDS]
                + [f"{fmt(NS(r)['latency_p50'], 2)} / {fmt(NS(r)['latency_p95'], 2)}"] for r in order if host_of(r) == h]
        t_lat.append(f"**{h}** ({HOST_NOTE.get(h, 'cách đo chưa mô tả')})\n\n" + table(
            ["Cấu hình / chế độ"] + [f"ViMedCSS {c} (s)" for c in CONDS] + ["Không lời (s)"], rows))
    t_lat = "\n\n".join(t_lat)

    def cost(r):
        return run_cost(r, runs[r])

    def billed(r):  # seconds billed: Groq has a minimum per request, Azure bills the audio seconds, Kaggle is not billed
        h = host_of(r)
        return fmt(runs[r]["billed_s"], 0) if h == "Groq" else fmt(runs[r]["audio_s"], 0) if h == "Azure" else "không tính phí" if h == "Kaggle T4" else "?"

    def usd_hour(r):
        h = host_of(r)
        if h == "Groq":
            return f"${fmt(PRICE[cfg_of(r)] * runs[r]['billed_s'] / runs[r]['audio_s'], 3)}"
        if h == "Azure":
            return f"${fmt(run_azure.AZURE_USD_PER_HOUR, 3)}"
        return "$0,000 (thời gian GPU gói miễn phí)" if h == "Kaggle T4" else "?"

    rows = [[lab(r), host_of(r), str(runs[r]["requests"]), str(runs[r]["errors"]), fmt(runs[r]["audio_s"], 0), billed(r),
             f"${fmt(cost(r), 4)}", usd_hour(r), str(runs[r]["retries_429"]) if host_of(r) == "Groq" else "n/a"] for r in order]
    paid = [r for r in order if host_of(r) != "Kaggle T4"]  # runs that call a paid API
    total = sum(cost(r) for r in order)
    t_cost = table(["Cấu hình / chế độ", "Nơi chạy", "Request", "Lỗi", "Giây âm thanh",
                    f"Giây tính phí (Groq: tối thiểu {fmt(run_groq.MIN_BILLED_S, 0)} s/request; Azure: theo giây)", "Chi phí ước tính",
                    "USD / giờ âm thanh (Groq đã tính luật tối thiểu)", "Số lần 429"], rows)
    groq_runs = [r for r in order if host_of(r) == "Groq"]
    avg_req_s = sum(runs[r]["audio_s"] for r in groq_runs) / sum(runs[r]["requests"] for r in groq_runs) if groq_runs else None

    # ----- generated summary: every number comes from the data above; only complete runs enter it -----
    plain_runs = [r for r in full if r.endswith("-plain")]
    vocab_runs = [r for r in full if r.endswith("-vocab")]
    nat_runs = [r for r in full if r.endswith("-vocabnat")]
    fhosts = list(dict.fromkeys(host_of(r) for r in full))
    mode_runs = [("plain", plain_runs), ("vocab", vocab_runs)] + ([("vocabnat", nat_runs)] if nat_runs else [])
    S = []
    if not full:
        S.append("Không có lượt nào chạy đủ số câu của manifest, nên không có tóm tắt (xem cảnh báo).")
    else:
        best = {c: min(full, key=lambda r: V(r, c)["raw"]["wer"]) for c in CONDS}
        dm = dsel(("model", "plain"))
        groq_cmp = ("**Model (plain, Groq)**: " + "; ".join(  # each delta carries its own condition: a dropped comparison leaves no gap
            f"{x[2]}: turbo {pct(V('groq-turbo-plain', x[2])['raw']['wer'])}, v3 {pct(V('groq-v3-plain', x[2])['raw']['wer'])}, "
            f"v3 trừ turbo {dtxt(x)}" for x in dm) + ". ") if dm else "**Model**: "
        S.append(groq_cmp + "WER thấp nhất mỗi điều kiện (mọi cấu hình chạy đủ): "
                 + "; ".join(f"{c}: {label(best[c])} ({pct(V(best[c], c)['raw']['wer'])})" for c in CONDS) + ".")
        if vocab_cfgs:
            S.append("**Vocab (danh sách oracle, chỉ phủ " + f"{P['oracle_occurrences_covered']}/{P['oracle_term_occurrences']} lần xuất hiện)**: "
                     + " ".join(
                f"`{cfg}`: độ đúng thuật ngữ plain→vocab " + ", ".join(
                    f"{c} {pct(V(cfg + '-plain', c)['raw']['term_acc'])}→{pct(V(cfg + '-vocab', c)['raw']['term_acc'])}" for c in CONDS)
                + "; chênh lệch WER vocab trừ plain " + ", ".join(f"{x[2]} {dtxt(x)}" for x in dsel(("vocab", cfg)))
                + "; FP thuật ngữ (mọi thuật ngữ oracle) plain→vocab " + ", ".join(
                    f"{c} {fp(cfg + '-plain', c, 'all')['fp']}→{fp(cfg + '-vocab', c, 'all')['fp']}" for c in CONDS)
                + ", trong đó thuật ngữ nằm trong danh sách prompt " + ", ".join(
                    f"{c} {fp(cfg + '-plain', c, 'list')['fp']}→{fp(cfg + '-vocab', c, 'list')['fp']}" for c in CONDS)
                + "; precision thuật ngữ (mọi oracle) plain→vocab " + ", ".join(
                    f"{c} {pct(fp(cfg + '-plain', c, 'all')['prec'])}→{pct(fp(cfg + '-vocab', c, 'all')['prec'])}" for c in CONDS)
                + "; số từ bị xoá (D) plain→vocab " + ", ".join(
                    f"{c} {V(cfg + '-plain', c)['raw_errors']['D']}→{V(cfg + '-vocab', c)['raw_errors']['D']}" for c in CONDS)
                + "; số câu để lọt cụm \"thuật ngữ\" của prompt vào kết quả (vocab, tổng ba điều kiện) "
                + str(sum(V(cfg + "-vocab", c)["prompt_leak"] for c in CONDS)) + " (plain: "
                + str(sum(V(cfg + "-plain", c)["prompt_leak"] for c in CONDS)) + ")." for cfg in vocab_cfgs))
        if has_nat and (nat_plain_cfgs or nat_list_cfgs):
            def tri(cfg, get):  # value per available mode, in MODES order: "plain/vocab/vocabnat"
                ms = [m for m in MODES if f"{cfg}-{m}" in fr]
                return "/".join(ms) + " " + "/".join(get(f"{cfg}-{m}") for m in ms)

            parts = []
            for cfg in dict.fromkeys(nat_plain_cfgs + nat_list_cfgs):
                t = [f"`{cfg}`:"]
                if cfg in nat_plain_cfgs:
                    t.append("WER vocabnat trừ plain " + ", ".join(f"{x[2]} {dtxt(x)}" for x in dsel(("vocabnat", cfg))) + ";")
                if cfg in nat_list_cfgs:
                    t.append("WER vocabnat trừ vocab (danh sách) " + ", ".join(f"{x[2]} {dtxt(x)}" for x in dsel(("vocabnat_list", cfg))) + ";")
                t.append("độ đúng thuật ngữ (recall, tập thuật ngữ của đoạn văn) " + ", ".join(
                    f"{c} {tri(cfg, lambda r: pct(V(r, c)['raw']['term_acc_nat']))}" for c in CONDS) + ";")
                t.append("FP thuật ngữ (tập của đoạn văn) " + ", ".join(
                    f"{c} {tri(cfg, lambda r: str(fp(r, c, 'nat')['fp']))}" for c in CONDS) + ";")
                t.append("FP thuật ngữ (mọi thuật ngữ oracle) " + ", ".join(
                    f"{c} {tri(cfg, lambda r: str(fp(r, c, 'all')['fp']))}" for c in CONDS) + ";")
                t.append(f"số câu có WER câu chưa lọc trên {fmt(100 * WHOLE_UTT_WER, 0)}% (Claude chọn), tức bị thay gần như cả câu (tổng ba điều kiện) "
                         + tri(cfg, lambda r: str(sum(1 for c in CONDS for e, n in zip(V(r, c)["raw"]["err"], V(r, c)["raw"]["n_words"])
                                                      if e / n > WHOLE_UTT_WER))) + ";")
                if f"{cfg}-vocabnat" in fr and V(f"{cfg}-vocabnat", "clean").get("prompt_copy") is not None:
                    nr = f"{cfg}-vocabnat"
                    t.append(f"số câu để lọt cụm \"thuật ngữ\" của prompt oracle (tổng ba điều kiện) vocabnat {sum(V(nr, c)['prompt_leak'] for c in CONDS)}; "
                             f"số câu sao chép prompt (kết quả chưa lọc có cụm {score.PROMPT_COPY_NGRAM} âm tiết liên tiếp của đoạn văn mà bản chuẩn không có) vocabnat "
                             f"{sum(V(nr, c)['prompt_copy'] for c in CONDS)} (" + ", ".join(f"{c} {V(nr, c)['prompt_copy']}" for c in CONDS) + ");")
                t.append("bịa sau lọc chỉ luật độ tin cậy " + tri(cfg, lambda r: pct(NS(r)["halluc_conf"])) + ", bộ lọc đầy đủ "
                         + tri(cfg, lambda r: pct(NS(r)["halluc_filt"])) + ".")
                parts.append(" ".join(t))
            S.append(f"**Vocabnat (đoạn văn tự nhiên: {len(P['vocabnat_terms'])} thuật ngữ tần suất cao nhất, phủ "
                     f"{P['vocabnat_occurrences_covered']}/{P['oracle_term_occurrences']} lần xuất hiện, {P['vocabnat_prompt_tokens']} token)**: "
                     + " ".join(parts) + " Clip không lời dùng cùng prompt IT cố định ở vocab và vocabnat, nên chênh lệch bịa giữa hai chế độ "
                     "này chỉ là biến động giữa các lượt chạy, không phải tác dụng của đoạn văn.")
        ref_terms = V(full[0], "clean")["raw"]["terms"]
        S.append("**Thuật ngữ code-switch (chưa lọc, mọi cấu hình chạy đủ và mọi điều kiện)**: độ đúng thuật ngữ (recall) "
                 + ", ".join(f"{m} {rng([V(r, c)['raw']['term_acc'] for r in rs for c in CONDS])}" for m, rs in mode_runs)
                 + "; CS-WER " + ", ".join(f"{m} {rng([V(r, c)['raw']['cs_wer'] for r in rs for c in CONDS])}" for m, rs in mode_runs)
                 + "; precision thuật ngữ (mọi thuật ngữ oracle) "
                 + ", ".join(f"{m} {rng([fp(r, c, 'all')['prec'] for r in rs for c in CONDS])}" for m, rs in mode_runs)
                 + f". Mẫu số là {ref_terms} thuật ngữ, nên một tỉ lệ có khoảng tin cậy 95% rộng khoảng "
                 f"±{fmt(100 * 1.96 * 0.5 / ref_terms ** 0.5, 0)} điểm (xấp xỉ nhị thức ở 50%; chưa tính CI cho từng chênh lệch). "
                 "Độ đúng thuật ngữ chỉ đo recall; FP và precision đếm thuật ngữ xuất hiện trong kết quả nhiều hơn trong bản chuẩn.")
        ex = sorted({e for r in vocab_runs + nat_runs for e in NS(r)["examples_after_filter"]})[:3]
        drops = lambda rs: ", ".join(f"{k} {sum(NS(r)['drop_reasons'].get(k, 0) for r in rs)}" for k in ("blocklist", "no_speech", "compression"))  # noqa: E731,E501
        shares = [r for r in full if runs[r]["seg_nsp_known"] > 0]
        zero = [r for r in shares if runs[r]["seg_nsp_pos"] == 0]
        S.append("**Bịa trên clip không lời**: trước lọc " + ", ".join(f"{m} {rng([NS(r)['halluc_raw'] for r in rs])}" for m, rs in mode_runs)
                 + "; sau lọc đầy đủ " + ", ".join(f"{m} {rng([NS(r)['halluc_filt'] for r in rs])}" for m, rs in mode_runs)
                 + "; sau lọc chỉ luật độ tin cậy (no_speech/logprob/compression, không blocklist) "
                 + ", ".join(f"{m} {rng([NS(r)['halluc_conf'] for r in rs])}" for m, rs in mode_runs)
                 + ". Segment bị bỏ theo luật (tổng các lượt plain): " + drops(plain_runs)
                 + "; (tổng các lượt vocab): " + drops(vocab_runs) + (f"; (tổng các lượt vocabnat): {drops(nat_runs)}" if nat_runs else "")
                 + ". `no_speech_prob` lớn nhất: " + ", ".join(f"{label(r)} {fmt(NS(r)['max_no_speech_prob'], 2)}" for r in full if host_of(r) != "Azure")
                 + ". Tỉ lệ segment có no_speech_prob > 0 (mọi clip): " + ", ".join(
                     f"{label(r)} {pct(runs[r]['seg_nsp_pos'] / runs[r]['seg_total'])}" for r in shares)
                 + (f". Các lượt {', '.join(label(r) for r in zero)} không có segment nào có no_speech_prob > 0, nên luật no_speech∧avg_logprob không thể kích hoạt ở đó; "
                    "luật compression_ratio không phụ thuộc no_speech_prob và vẫn kích hoạt được (số segment đã bỏ theo luật này trên clip không lời: "
                    + ", ".join(f"{label(r)} {NS(r)['drop_reasons'].get('compression', 0)}" for r in zero) + ")" if zero else "")
                 + ". Blocklist xuất phát từ log production của model turbo, nên chỉ số sau lọc đầy đủ thiên về các kiểu bịa của turbo; "
                 "chỉ số chỉ luật độ tin cậy không phụ thuộc blocklist"
                 + (". Ví dụ còn lại sau lọc ở các lượt vocab" + (" và vocabnat" if nat_runs else "") + ": " + ", ".join(f'"{e}"' for e in ex) if ex else "") + ".")
        all_fd = [V(r, c)["false_drop"] for r in full for c in CONDS]
        wer_gap = max(abs(V(r, c)["raw"]["wer"] - V(r, c)["filt"]["wer"]) for r in full for c in CONDS)
        thr = f"{fmt(100 * score.FALSE_DROP_HALLUC_WER, 0)}%"
        tot_h = sum(V(r, c)["false_drop_halluc"] for r in full for c in CONDS)
        tot_g = sum(V(r, c)["false_drop_good"] for r in full for c in CONDS)
        half = f"{fmt(100 * score.FALSE_DROP_HALF_RIGHT, 0)}%"
        tot_half = sum(V(r, c)["false_drop_half_right"] for r in full for c in CONDS)
        tot_half_h = sum(V(r, c)["false_drop_half_right_halluc"] for r in full for c in CONDS)
        S.append(f"**Câu có lời bị bộ lọc xoá thành rỗng**: {rng(all_fd)} số câu (mọi lượt chạy đủ và điều kiện). Tách theo WER của câu trước khi lọc: "
                 f"ảo giác trên câu có lời bị lọc bắt (WER câu chưa lọc trên {thr}, tức số lỗi lớn hơn một nửa số từ chuẩn; đây chỉ là tiêu chí về mức sai, "
                 f"không chứng minh model bịa cả câu) {tot_h} lần; cắt nhầm thật (WER câu chưa lọc tối đa {thr}) {tot_g} lần. "
                 f"Trong mọi câu bị xoá (cả hai nhóm), số câu mà ít nhất {half} số từ chuẩn đã nghe đúng trước khi lọc (số từ khớp chia số từ chuẩn): "
                 f"{tot_half} lần, trong đó {tot_half_h} nằm ở nhóm ảo giác theo ngưỡng WER; theo lượt: "
                 + ", ".join(f"{label(r)} {sum(V(r, c)['false_drop_half_right'] for c in CONDS)}" for r in full)
                 + ". Số clip tham chiếu khác nhau bị xoá ở từng lượt (ảo giác / cắt nhầm thật): "
                 + ", ".join(f"{label(r)} {distinct(r, 'false_drop_halluc_ref_ids')} / {distinct(r, 'false_drop_good_ref_ids')}" for r in full)
                 + f". Chênh lệch WER trước và sau lọc lớn nhất: {fmt(100 * wer_gap, 1)} điểm.")
        lat = lambda cfg, k: [x[k] for r in full if cfg_of(r) == cfg for x in [V(r, c) for c in CONDS] + [NS(r)]]  # noqa: E731
        for h in fhosts:  # one sentence per host: latencies of different hosts are never put side by side
            hc = [c for c in fcfgs if host_of(c + "-plain") == h]
            where = {"Groq": "Groq, từ Việt Nam", "Kaggle T4": "Kaggle T4, GPU gói miễn phí"}.get(h, h + ", từ máy chạy script")
            S.append(f"**Độ trễ** ({where}): p50 " + "; ".join(
                f"`{cfg}` {rng(lat(cfg, 'latency_p50'), lambda v: fmt(v, 2) + ' s')}" for cfg in hc)
                + "; p95 lớn nhất " + "; ".join(f"`{cfg}` {fmt(max(lat(cfg, 'latency_p95')), 2)} s" for cfg in hc) + ".")
        cost_parts = []
        for cfg in fcfgs:
            r0 = next(r for r in full if cfg_of(r) == cfg)
            h = host_of(r0)
            if h == "Groq":
                cost_parts.append(f"`{cfg}` ${fmt(PRICE[cfg] * runs[r0]['billed_s'] / runs[r0]['audio_s'], 3)} mỗi giờ âm thanh")
            elif h == "Azure":
                cost_parts.append(f"`{cfg}` ${fmt(run_azure.AZURE_USD_PER_HOUR, 3)} mỗi giờ âm thanh (giá niêm yết, tính theo giây)")
            else:
                cost_parts.append(f"`{cfg}` $0 chi phí API (thời gian GPU gói miễn phí Kaggle)")
        S.append(f"**Chi phí**: tổng ước tính ${fmt(total, 2)} cho {sum(runs[r]['requests'] for r in paid)} request gọi API trả phí, "
                 + "; ".join(cost_parts) + (f" (Groq đã tính luật tối thiểu {fmt(run_groq.MIN_BILLED_S, 0)} s/request)." if groq_runs else "."))
        if dsel(("host", "plain")) or dsel(("host", "vocab")) or dsel(("host", "vocabnat")):
            S.append("**Cùng model Whisper large-v3, khác nơi chạy (`fw-whisper-v3` trừ `groq-v3`)**: " + "; ".join(
                f"{m} " + ", ".join(f"{x[2]} {dtxt(x)}" for x in dsel(("host", m))) for m in MODES if dsel(("host", m)))
                + ". Chênh lệch phản ánh khác biệt về bản model/lượng tử hoá/tham số giải mã của nhà cung cấp, không phải khác biệt về model.")
    summary = "\n".join(f"{i}. {s}" for i, s in enumerate(S, 1))
    notes = "\n".join(f"- {n}" for n in HAND_NOTES)

    kinds = NS(order[0])["by_kind"]
    host_dates = {}  # per host: run dates stored in the records (old runs: file date), plus the Kaggle notebook's own date
    for h in hosts:
        infos = [runs[r]["run_date"] for r in order if host_of(r) == h and "run_date" in runs[r]]
        ds = sorted({x for i in infos for x in i["dates"]} | ({scores["meta"]["fw"]["date"]} if h == "Kaggle T4" and scores.get("meta") else set()))
        host_dates[h] = (ds, any(i["source"] == "mtime" for i in infos))
    dates_txt = "; ".join(
        f"ngày chạy {h}: {', '.join(ds) or 'không rõ'}" + (" (một số lượt chưa ghi trong file kết quả, lấy theo ngày sửa file lần cuối; có thể lệch nếu lượt được chạy tiếp vào ngày khác)" if mt else "")
        for h, (ds, mt) in host_dates.items())
    groq_dates = ", ".join(host_dates.get("Groq", ([], False))[0]) or "không rõ"
    k = lambda name: kinds.get(name, {}).get("n", 0)  # noqa: E731
    widths = [100 * (V(r, c)["raw"]["wer_ci"][1] - V(r, c)["raw"]["wer_ci"][0]) for r in order for c in CONDS]
    warn_md = ("\n".join(f"> CẢNH BÁO: {w}" for w in warnings) + "\n\n") if warnings else ""

    absent = [c for c in CONFIG_ORDER if c not in cfgs]
    scope = ("Phạm vi: " + "; ".join(f"**{h}** ({', '.join(f'`{c}`' for c in cfgs if host_of(c + '-plain') == h)})" for h in hosts)
             + ". Chế độ: " + ", ".join(f"`{m}`" for m in MODES if any(r.endswith(m) for r in order)) + "."
             + (f" Chưa có lượt chạy: {', '.join(f'`{c}`' for c in absent)}." if absent else ""))
    meta = scores.get("meta", {}).get("fw")
    meta_txt = ""
    if meta:  # versions recorded by the Kaggle notebook
        meta_txt = (f"- Kaggle: ngày chạy {meta['date']}, faster-whisper {meta['faster_whisper']}, ctranslate2 {meta['ctranslate2']}, "
                    f"GPU {meta['gpu']}, {meta['compute_type']}; model: " + ", ".join(
                        f"`{c['model_id']}` (revision {c['revision'][:10]})" for c in meta["configs"].values()) + ".\n")
    azure_txt = ""
    if "Azure" in hosts:
        azure_txt = (f"- Azure: Speech SDK, `{run_azure.LANGUAGE}`, nhận dạng liên tục (clip có thể dài hơn 15 s); `vocab` = Phrase List với cùng thuật ngữ oracle "
                     f"như prompt Groq (và cùng danh sách IT cố định cho clip không lời); `vocabnat` = Phrase List với đúng các thuật ngữ dùng trong đoạn văn. "
                     f"Phrase List giữ parity với prompt Groq: đúng {len(P['oracle_terms_in_prompt'])}/{P['oracle_unique_terms']} thuật ngữ oracle nằm trong prompt "
                     f"(phủ {P['oracle_occurrences_covered']}/{P['oracle_term_occurrences']} lần xuất hiện), không thêm thuật ngữ nào dù Phrase List không chịu giới hạn "
                     f"{run_groq.PROMPT_TOKEN_LIMIT} token của prompt Whisper; làm vậy là chủ ý để hai bên so công bằng, nhưng Azure có thể khá hơn nếu được đưa đủ danh sách. Giá {fmt(run_azure.AZURE_USD_PER_HOUR, 2)} USD/giờ âm thanh "
                     "(Speech to Text real-time Standard, vùng southeastasia), tính theo giây, không tối thiểu mỗi request; nguồn Azure Retail Prices API "
                     "(prices.azure.com, meter `S1 Speech To Text`) ngày truy vấn 2026-11-02, chưa trừ 5 giờ miễn phí mỗi tháng. Phrase List không thấy tính phí riêng (chưa kiểm chứng thêm). "
                     "Azure trả chữ hiển thị (có dấu câu, số bằng chữ số) và không trả `no_speech_prob`, `avg_logprob`, `compression_ratio`: "
                     "các trường này là null, nên bộ lọc chỉ áp dụng được luật blocklist và luật 1 âm tiết.\n")
    kaggle_txt = ""
    if "Kaggle T4" in hosts:
        kaggle_txt = ("- Kaggle (faster-whisper): `beam_size=5`, `temperature=0`, `language=vi`, `vad_filter=False`; ba ngưỡng tự lọc của faster-whisper "
                      "(`no_speech_threshold`, `log_prob_threshold`, `compression_ratio_threshold`) được tắt để kết quả thô, vì bộ lọc được đo riêng (Claude chọn). "
                      "`vocab` và `vocabnat` dùng `initial_prompt` với đúng prompt Groq (đóng gói trong dataset, byte giống nhau); model được tải đúng revision đã ghi. Chi phí API là 0 USD: chỉ tốn thời gian GPU của gói miễn phí.\n")
    vocabnat_txt = ""
    if has_nat:
        vocabnat_txt = (f"- Chế độ `vocabnat` = **đoạn văn tự nhiên** (Claude chọn): một khung câu kiểu bài giảng, kết thúc bằng câu hỏi, chứa {len(P['vocabnat_terms'])} thuật ngữ tần suất cao nhất "
                        f"trong danh sách ({P['vocabnat_occurrences_covered']}/{P['oracle_term_occurrences']} lần xuất hiện), {P['vocabnat_prompt_tokens']} token trong ngân sách {P['token_budget']}. "
                        "Khung câu chung cho mọi thuật ngữ, không khớp ngữ nghĩa từng thuật ngữ. Clip không lời dùng cùng prompt IT cố định như `vocab`. "
                        "Các số \"tập thuật ngữ của đoạn văn\" cho plain, vocab và vocabnat dùng cùng một tập thuật ngữ nên so ngang được.\n")
    title_hosts = " / ".join(hosts)
    nat_sec = (f"\n### Tập thuật ngữ của đoạn văn vocabnat (cùng tập cho mọi chế độ)\n\n{t_nat}\n") if has_nat else ""
    kaggle_cost_txt = "Kaggle không tốn chi phí API (thời gian GPU của gói miễn phí)." if "Kaggle T4" in hosts else ""
    groq_min_txt = (f" Cột USD/giờ của Groq cao hơn giá niêm yết vì luật tối thiểu {fmt(run_groq.MIN_BILLED_S, 0)} s mỗi request: độ dài trung bình một request là {fmt(avg_req_s, 1)} s."
                    if groq_runs else "")
    groq_cost_txt = ""
    if groq_runs:
        groq_cost_txt = (f"- Chi phí Groq: giá công bố tại console.groq.com/docs/speech-to-text ngày {run_groq.GROQ_PRICE_CHECKED} (ngày đọc giá, không phải ngày chạy): " + ", ".join(
            f"`{cfg}` {fmt(PRICE[cfg], 3)} USD/giờ" for cfg in cfgs if cfg in PRICE)
            + f", tối thiểu {fmt(run_groq.MIN_BILLED_S, 0)} s mỗi request. Độ trễ Groq đo từ mạng tại Việt Nam, tuần tự (một request tại một thời điểm), "
            "chỉ tính lần gọi thành công cuối (không gồm thời gian chờ sau 429).\n")

    hits = lambda rs: rng([V(r, c)["raw"]["terms_unanchored_hit"] for r in rs for c in CONDS], str)  # noqa: E731
    unanch_txt = (f"**Nhãn không gắn được**: {F['en_spans_unanchored']}/{F['en_spans_total']} nhãn `en_spans` không tìm thấy trong bản chuẩn đã chuẩn hoá "
                  "(chính tả của nhãn khác chính tả của câu), nên không gắn được vào vị trí câu và không vào CS-WER. Số lần trúng ở các nhãn này, mỗi điều kiện và mỗi lượt: "
                  + ", ".join(f"{m} {hits(rs)}" for m, rs in mode_runs)
                  + ". Một lần trúng nghĩa là model chép đúng chính tả của nhãn dù bản chuẩn viết khác, nên độ đúng thuật ngữ của các chế độ có prompt có thể "
                  "được cộng thêm từ chính prompt.")
    W = [  # numbered automatically; host-specific items appear only when that host has runs
        f"**Cỡ mẫu**: {n_speech} câu và {n_ns} clip không lời. CI 95% của WER rộng {rng(widths, lambda v: fmt(v, 1))} điểm phần trăm; chênh lệch nhỏ hơn CI không có ý nghĩa. Tỉ lệ bịa trên {n_ns} clip\n"
        f"   có độ phân giải {fmt(100 / n_ns, 1)} điểm mỗi clip.",
        "**Miền y khoa là đại diện cho thuật ngữ IT**: câu ViMedCSS là bài nói y khoa pha tiếng Anh, không phải phỏng vấn IT. Không suy ra trực tiếp\n"
        "   độ đúng với FastAPI, PostgreSQL, JOIN.",
        f"**Oracle vocab**: kết quả `vocab` và `vocabnat` trên ViMedCSS là cận trên, vì prompt được xây từ chính đáp án của bộ test (danh sách phủ\n"
        f"   {fmt(100 * P['oracle_occurrences_covered'] / P['oracle_term_occurrences'], 0)}% lần xuất hiện). Trong thực tế, danh sách từ JD sẽ không phủ hết và sẽ có từ gây nhiễu.",
        unanch_txt,
        "**GigaSpeech 2 chưa hỗ trợ** (xem trên): chưa có số trên tiếng Việt hội thoại tổng quát và chưa có kiểm tra tác hại của prompt IT trên lời nói không liên quan.",
        "**Rủi ro rò rỉ dữ liệu huấn luyện**: ViMedCSS có nguồn là video YouTube; không loại trừ được việc các model đã thấy âm thanh tương tự.",
        "**Nhiễu MUSAN chưa nghe từng file**: một clip \"không lời\" có thể chứa tiếng người và làm tăng tỉ lệ bịa. Không có clip tiếng gõ phím (MUSAN không có nhãn theo file).",
        "**Ngưỡng bộ lọc là điểm khởi đầu**, chưa tinh chỉnh; Groq và faster-whisper trả `no_speech_prob`/`avg_logprob` theo segment (một số kết quả chỉ có một segment bao cả câu), Azure không trả các trường này.",
    ]
    if has_nat:
        W.append("**Vocabnat chỉ là một cách viết prompt**: khung câu chung, các thuật ngữ nằm trong câu nhưng khung không nói gì về ngữ nghĩa từng thuật ngữ; "
                 "kết quả không đại diện cho mọi cách viết prompt tự nhiên (một prompt viết tay theo từng thuật ngữ có thể cho kết quả khác).")
    if groq_runs:
        W.append(f"**Độ trễ Groq** chỉ so được giữa hai model Groq trong cùng lượt này, từ mạng tại Việt Nam, tuần tự. Các request sau này có giãn cách {fmt(run_groq.MIN_INTERVAL_S, 1)} s\n"
                 "   (giới hạn số request mỗi phút của gói miễn phí)"
                 + ("; **phần đầu của lượt `groq-turbo` / plain chạy trước khi thêm giãn cách** (bị 429 nhiều hơn), rồi được chạy tiếp\n"
                    "   từ phần đã xong. Độ trễ chỉ tính lần gọi thành công nên ảnh hưởng không đáng kể, nhưng đây là khác biệt về cách chạy" if "groq-turbo-plain" in runs else "")
                 + ". Không dùng để so với Kaggle hoặc Azure.")
        W.append(f"Số liệu Groq gắn với phiên bản model Groq phục vụ vào ngày chạy ({groq_dates}) (`whisper-large-v3-turbo`, `whisper-large-v3`); Groq có thể đổi checkpoint phía sau tên model mà không báo.")
    if "Kaggle T4" in hosts:
        W.append("**Độ trễ Kaggle** đo trên GPU T4 dùng chung của gói miễn phí, tuần tự, model float16: chỉ so giữa các cấu hình Kaggle với nhau, không so với Groq hay Azure.")
    if any(cfg_of(r) == "fw-phowhisper-large" for r in order):
        W.append("**PhoWhisper-large là bản tinh chỉnh** của Whisper (VinAI), không phải model gốc; bản CT2 dùng ở đây do bên thứ ba chuyển đổi (không phải VinAI). "
                 "Hành vi của `initial_prompt` trên model tinh chỉnh này **chưa được kiểm chứng**: kết quả `vocab` của nó có thể không phản ánh tác dụng thật của prompt (có thể bị bỏ qua hoặc gây nhiễu). "
                 "So sánh PhoWhisper với Whisper v3 gồm cả khác biệt về dữ liệu tinh chỉnh, không chỉ kiến trúc.")
    if "Azure" in hosts:
        W.append("**Azure**: chữ hiển thị của Azure (dấu câu, chuẩn hoá số) khác kiểu viết của Whisper và của người chú thích; chuẩn hoá chấm điểm giảm nhưng không xoá hết khác biệt. "
                 "Phrase List chỉ làm lệch xác suất về các cụm đã cho, không phải prompt ngữ cảnh nên không so ngang với `initial_prompt`. "
                 "Không có `no_speech_prob` nên hiệu quả bộ lọc trên Azure chỉ đến từ blocklist và luật 1 âm tiết.")
    W += [
        "**Chữ số**: STT viết số bằng chữ bị tính lỗi so với bản chuẩn (xem \"Cách đo\"); WER có thể cao hơn thực tế ở những câu có số.",
        f"**So sánh nhiều lần**: {len(deltas)} khoảng tin cậy ghép cặp ở bảng chênh lệch chưa được hiệu chỉnh cho so sánh nhiều lần; một số khoảng \"rõ\" có thể là ngẫu nhiên.",
    ]
    warn_list = "\n".join(f"{i}. {w}" for i, w in enumerate(W, 1))

    md = f"""# Kết quả benchmark STT tiếng Việt: {title_hosts} ({d})

Các số trong báo cáo này chỉ so sánh với nhau khi cùng điều kiện; lượt chạy của các nơi chạy khác nhau có thể cách nhau vài giờ. Ngày trong tiêu đề là ngày lập báo cáo,
không phải ngày chạy; {dates_txt}. Mã nguồn: `ai-services/evaluation/stt/`
(`prepare.py`, `run_groq.py`, `run_azure.py`, `kaggle_faster_whisper.ipynb`, `score.py`, `report.py`). {scope}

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
| GigaSpeech 2 (vi, test) | HF `speechcolab/gigaspeech2` | Gated (form + HF_TOKEN); điều khoản chỉ cho nghiên cứu/giáo dục phi thương mại, áp dụng cả cho nhân viên của công ty vì lợi nhuận | **Không có**: chưa hỗ trợ (xem dưới) |

**GigaSpeech 2 chưa hỗ trợ trong bộ công cụ này, nên không nằm trong báo cáo.** Có ba điểm kỹ thuật chưa làm: `run_groq.build_items` chỉ chạy điều kiện `clean` cho mọi tập
ngoài ViMedCSS (không có `noisy`, `badmic`); `build_prompts` chỉ đọc các hàng ViMedCSS và `run_groq.py` ghi đè `prompts.json` mỗi lượt từ manifest đang đọc; mỗi lượt chạy chỉ đọc một manifest
(GigaSpeech 2 có file riêng `manifest.gigaspeech2.jsonl`). Ngoài ra bộ này bị gated (cần HF_TOKEN) và điều khoản chỉ cho nghiên cứu phi thương mại, chưa đối chiếu với tư cách công ty của the company;
đường tải của `prepare.py` chưa từng chạy thật. Hệ quả: toàn bộ số WER/CS-WER đến từ một bộ duy nhất, **miền y khoa** (không phải IT, không phải hội thoại tự nhiên), và chưa có phép thử
"prompt IT cố định có làm hại câu không liên quan không" trên lời nói thật. Cần làm thêm trước khi dùng: sửa ba điểm trên, kiểm tra điều khoản, rồi chạy lại các lượt.

## Cách đo

- Tham số gọi Groq: `language=vi`, `temperature=0`, `response_format=verbose_json`. Chuẩn hoá chấm điểm: một hàm `normalize` cho mọi hệ thống
  (NFC, chữ thường, bỏ dấu câu, giữ dấu thanh, tách theo khoảng trắng). **Chữ số được giữ nguyên và số thập phân bị tách**
  (`0,98` thành `0 98`), nên khi STT viết số bằng chữ ("không phẩy chín tám") thì tính là lỗi dù đọc đúng.
- WER/CER gộp theo toàn bộ câu (tổng lỗi / tổng từ). CI 95% bằng bootstrap theo câu ({score.BOOTSTRAP_ITERS} lần, seed {score.BOOTSTRAP_SEED}, Claude chọn).
  So sánh hai cấu hình dùng bootstrap ghép cặp trên cùng các câu.
- **Nhãn code-switch (`en_spans`) do người chú thích ViMedCSS đánh dấu**: gồm cả từ mượn, phiên âm và tên riêng, không chỉ tiếng Anh thuần.
  *Độ đúng thuật ngữ* = tỉ lệ thuật ngữ xuất hiện đủ và liền nhau (sau chuẩn hoá) trong kết quả. *CS-WER* = lỗi thay thế/xoá trên các âm tiết
  thuộc thuật ngữ, chia cho số âm tiết thuật ngữ (lỗi chèn không quy được về thuật ngữ nên không tính).
  *Câu để lọt cụm "thuật ngữ"* = kết quả chứa cụm "thuật ngữ" (từ phần mở đầu của prompt oracle) mà câu chuẩn không chứa.
- Bịa (hallucination) = tỉ lệ clip không lời có kết quả khác rỗng sau chuẩn hoá, đo ba lần: trước lọc, sau bộ lọc đầy đủ, và sau **chỉ luật độ tin cậy** (`no_speech_prob`/`avg_logprob`/`compression_ratio`, không blocklist, không luật 1 âm tiết).
  Bộ lọc đầy đủ thực chất chủ yếu là chỉ số blocklist, và blocklist xuất phát từ log production của model turbo nên thiên về kiểu bịa của turbo; cột chỉ luật độ tin cậy không phụ thuộc blocklist.
  Cắt nhầm = câu có lời mà kết quả chưa lọc khác rỗng nhưng bị bộ lọc xoá thành rỗng; tách làm hai theo WER của câu trước khi lọc (Claude chọn ngưỡng {fmt(100 * score.FALSE_DROP_HALLUC_WER, 0)}%):
  **ảo giác trên câu có lời bị lọc bắt** (WER câu chưa lọc trên ngưỡng, tức số lỗi lớn hơn một nửa số từ chuẩn; chỉ là tiêu chí mức sai, câu vẫn có thể đúng một phần) và **cắt nhầm thật** (WER câu chưa lọc tối đa ngưỡng).
  Vì WER cao không đồng nghĩa với bịa cả câu, báo cáo đếm thêm số câu bị xoá mà ít nhất {fmt(100 * score.FALSE_DROP_HALF_RIGHT, 0)}% số từ chuẩn đã nghe đúng trước khi lọc (số từ khớp chia số từ chuẩn, mọi từ tính theo căn chỉnh WER).
- Các ngưỡng WER câu do Claude chọn và **chưa tinh chỉnh** (chưa thử ngưỡng khác, nên số câu mỗi nhóm đổi theo ngưỡng): {fmt(100 * score.FALSE_DROP_HALLUC_WER, 0)}% (phân loại câu bị xoá) và {fmt(100 * score.FALSE_DROP_HALF_RIGHT, 0)}% (nửa số từ chuẩn đã nghe đúng), cùng với {fmt(100 * WHOLE_UTT_WER, 0)}% (đếm câu bị thay gần như cả câu ở phần tóm tắt vocabnat).
- **Sao chép prompt (vocabnat)** = số câu có kết quả chưa lọc chứa một cụm {score.PROMPT_COPY_NGRAM} âm tiết liên tiếp (sau chuẩn hoá) của đoạn văn prompt mà bản chuẩn của câu đó không chứa cụm ấy
  ({score.PROMPT_COPY_NGRAM} do Claude chọn). Chỉ bắt được việc chép nguyên cụm; chép ngắn hơn không được đếm, và một cụm trùng ngẫu nhiên cũng được đếm.
- Bộ lọc (ngưỡng khởi điểm, Claude chọn, chưa tinh chỉnh): bỏ segment khi `no_speech_prob > {fmt(score.NO_SPEECH_PROB_MAX, 1)}` **và** `avg_logprob < {fmt(score.AVG_LOGPROB_MIN, 1)}`, hoặc
  `compression_ratio > {fmt(score.COMPRESSION_RATIO_MAX, 1)}`; bỏ segment chứa cụm trong blocklist đã chuẩn hoá ({len(score.BLOCKLIST)} cụm định sẵn từ trước khi chạy, không chỉnh theo kết quả này nhưng lấy từ log production của model turbo:
  "hãy subscribe cho kênh", "cảm ơn các bạn đã theo dõi", "đăng ký kênh", "hẹn gặp lại các bạn trong video", "cảm ơn các bạn đã xem video"); bỏ kết quả chỉ có 1 âm tiết khi âm thanh < {fmt(score.SHORT_AUDIO_S, 1)} s
  (clip ngắn nhất trong bộ này dài {fmt(F['min_clip_s'], 1)} s, nên luật cuối chưa được thử).
- Điều kiện: `noisy` = trộn nhiễu MUSAN ở SNR {" và ".join(str(x) for x in prepare.SNRS)} dB xen kẽ; `badmic` = **mô phỏng codec** (băng thông 300-3400 Hz bằng band-pass ffmpeg rồi mp3 32 kbps),
  không phải micro thật và không phải WebRTC/Opus (mất gói, AGC, khử nhiễu của trình duyệt không được mô phỏng).
- Ngày chạy theo nơi chạy: {dates_txt}.
- Lượt **CHƯA ĐỦ** (Claude chọn quy tắc này): số câu (n) của một nhóm (điều kiện) khác số câu trong manifest; bản ghi lỗi không được tính vào n nên làm n thiếu đi, và chỉ so n, không xét riêng số bản ghi lỗi. Lượt đó vẫn hiện trong bảng, gắn nhãn CHƯA ĐỦ và có dòng cảnh báo,
  nhưng bị loại khỏi "WER thấp nhất", khỏi phần tóm tắt và khỏi mọi so sánh ghép cặp.
- So sánh ghép cặp ghép theo id câu (không theo vị trí); nếu hai lượt chỉ chung một phần id thì ghép trên phần giao và có cảnh báo.
- Chế độ `vocab` trên ViMedCSS = **oracle vocab dạng danh sách**: prompt là một câu mở đầu ngắn rồi danh sách thuật ngữ cách nhau bằng dấu phẩy (không phải đoạn văn tự nhiên),
  lấy từ chính các nhãn `en_spans` của bộ test, nên là cận trên không thực tế.
  {P['oracle_unique_terms']} thuật ngữ khác nhau ({P['oracle_term_occurrences']} lần xuất hiện) không vừa giới hạn {run_groq.PROMPT_TOKEN_LIMIT} token của Groq, nên danh sách
  được điền theo thứ tự tần suất giảm dần đến {P['oracle_prompt_tokens']} token (đếm bằng tokenizer Whisper, ngân sách {P['token_budget']}):
  chứa {len(P['oracle_terms_in_prompt'])}/{P['oracle_unique_terms']} thuật ngữ, phủ {P['oracle_occurrences_covered']}/{P['oracle_term_occurrences']} lần xuất hiện.
  Vì vậy bảng code-switch tách độ đúng theo thuật ngữ trong/ngoài prompt. Prompt là một danh sách chung cho mọi câu (không theo từng câu).
{vocabnat_txt}- Số thuật ngữ thừa (FP) = số lần một thuật ngữ trong tập từ vựng xuất hiện trong kết quả nhiều hơn trong bản chuẩn của chính câu đó (tính theo chuỗi âm tiết đã chuẩn hoá, không chồng lặp); precision = đúng / (đúng + thừa),
  với đúng = số lần xuất hiện khớp (tối đa bằng số lần trong bản chuẩn). Ba tập từ vựng: danh sách prompt vocab, đoạn văn vocabnat, mọi thuật ngữ oracle.
- Trên clip không lời, chế độ `vocab` (và `vocabnat`) dùng prompt IT cố định ({P['it_prompt_tokens']} token): `{P['it_prompt']}`
{groq_cost_txt}{meta_txt}{kaggle_txt}{azure_txt}
## Kết quả ViMedCSS: WER và CER

Ngoặc vuông là CI 95% của WER chưa lọc. {n_speech} câu mỗi điều kiện, nên chỉ chênh lệch lớn mới đáng tin.

{t_wer}

### Chênh lệch ghép cặp (WER chưa lọc)

{t_delta}

## Kết quả ViMedCSS: thuật ngữ code-switch (chưa lọc)

{t_cs}
{nat_sec}
## Bịa trên clip không lời

{t_hal}

## Bộ lọc: cắt nhầm trên câu có lời

Mỗi ô: tỉ lệ câu bị xoá thành rỗng (số câu: ảo giác trên câu có lời bị lọc bắt, cắt nhầm thật) / tỉ lệ câu bị đổi chữ / tỉ lệ câu rỗng sẵn từ model.
Ảo giác trên câu có lời bị lọc bắt = câu bị xoá mà WER câu trước khi lọc trên {fmt(100 * score.FALSE_DROP_HALLUC_WER, 0)}% (ngưỡng Claude chọn, chưa tinh chỉnh; không có nghĩa là cả câu bịa); cắt nhầm thật = tối đa ngưỡng đó.
Số câu bị xoá mà ít nhất nửa số từ chuẩn đã nghe đúng trước khi lọc được đếm riêng ở phần tóm tắt.

{t_fd}

Số clip tham chiếu khác nhau (gộp ba điều kiện), vì cùng một clip có thể bị xoá ở nhiều điều kiện:

{t_fd2}

## Độ trễ (p50 / p95, giây)

Chỉ so trong cùng nơi chạy: mỗi nơi chạy một bảng riêng, không so độ trễ giữa Groq, Kaggle T4 và Azure (mạng, phần cứng và cách đo khác nhau).

{t_lat}

## Chi phí

{t_cost}

Tổng ước tính cho cả lượt: **${fmt(total, 4)}**, {'dưới' if total <= run_groq.COST_CAP_USD else 'VƯỢT'} trần ${fmt(run_groq.COST_CAP_USD, 0)} (trần áp dụng cho một lần chạy đầy đủ). {kaggle_cost_txt}{groq_min_txt}

## Cảnh báo

{warn_list}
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
