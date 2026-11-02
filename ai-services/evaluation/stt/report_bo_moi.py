"""Render the Markdown report (Vietnamese) for the two new test sets (FLEURS vi, vi-asr-tech-test) plus the "Chọn STT cho VoxHire" section.

Usage: python report_bo_moi.py [--date YYYY-MM-DD] [--force]
Reads runs/bo-moi/scores.json (score_sets.py) and, read-only, runs/scores.json (ViMedCSS clean plain and the non-speech clips);
writes ../__document__/stt-benchmark/ket-qua-<date>-bo-moi.md and refuses to overwrite an existing file without --force.
Every number is produced by code. Hand-written prose (HAND_NOTES, HAND_WARNINGS, SELECT_NOTES and the sentences inside the section
functions) has no digits (enforced by tests); licenses, thresholds and counts are data inserted by code. Comparisons are made only inside
one set and one mode. The report holds aggregate numbers only (no transcripts). The selection section ranks, it does not choose.
"""
import argparse
import json
import sys
from datetime import date
from pathlib import Path

import numpy as np

import prepare
import report
import score
import score_sets
from report import cfg_of, fmt, host_of, label, pct, pts, table

STT_DIR = report.STT_DIR
SETS = score_sets.SETS  # ("fleurs", "techtest")
MODELS = ["groq-turbo", "groq-v3", "fw-phowhisper-large", "fw-whisper-v3"]  # the four models compared; same order as report.CONFIG_ORDER
MODES = ("plain", "it")  # report.MODES does not know `it`
LABEL_NOISE_WER = 0.5  # (Claude chọn) an utterance every complete plain run gets this wrong is a hint that its reference may be wrong
SET_INFO = {
    "fleurs": {"short": "FLEURS", "name": "FLEURS vi_vn (test)", "source": f"HF `{prepare.FLEURS_REPO}`, tách vi_vn test",
               "license": "CC-BY-4.0", "sampling": f"mẫu ngẫu nhiên cố định bởi seed {prepare.SEED}"},
    "techtest": {"short": "tech-test", "name": "vi-asr-tech-test", "source": f"HF `{prepare.TECH_REPO}`",
                 "license": "CC BY-NC 4.0", "sampling": f"lấy toàn bộ hàng của bộ (seed {prepare.SEED} không đổi kết quả)"},
}
# Selection columns: (key, header, set, mode). ViMedCSS comes from the old scores, the rest from the new ones.
COLUMNS = [("vimedcss", "ViMedCSS clean, plain", "vimedcss", "plain"), ("fleurs", "FLEURS, plain", "fleurs", "plain"),
           ("techtest-plain", "tech-test, plain", "techtest", "plain"), ("techtest-it", "tech-test, IT", "techtest", "it")]
HOW = {"Groq": "API Groq (gọi qua mạng)", "Kaggle T4": "tự chạy trên GPU (faster-whisper)"}

# Hand-written prose: no digits (test_hand_text_has_no_digits). Figures are in the generated tables and "Số liệu:" lines.
HAND_NOTES = [
    "Mỗi bảng chỉ so sánh trong cùng một bộ và cùng một chế độ. Không đặt số của bộ này cạnh số của bộ khác: hai bộ khác miền, khác độ dài câu và khác cỡ mẫu.",
    "Chế độ plain không có prompt. Chế độ IT gắn một prompt IT cố định vào mọi clip; so với plain, nó cho thấy prompt giúp hay hại trên bộ không có nhãn thuật ngữ.",
    "Một lượt chưa đủ là lượt có bản ghi lỗi hoặc có số câu khác số câu của bộ. Lượt đó vẫn hiện trong bảng, gắn nhãn CHƯA ĐỦ, nhưng bị loại khỏi xếp hạng và khỏi so sánh ghép cặp.",
    "Độ đúng từ ASCII chỉ là chỉ báo thô về từ tiếng Anh và thuật ngữ, vì hai bộ này không có nhãn đoạn tiếng Anh; xem phần quy tắc để biết từ nào được tính.",
    "Chênh lệch gọi là rõ khi khoảng tin cậy ghép cặp không chứa số không; khoảng tin cậy được bootstrap theo câu, chưa hiệu chỉnh cho so sánh nhiều lần.",
]

# One entry per mandatory warning, keyed by topic; code appends the numbers on a "Số liệu:" line.
HAND_WARNINGS = {
    "sample": "**Cỡ mẫu nhỏ, khoảng tin cậy rộng**: cỡ mẫu của mỗi bộ nhỏ, nên chênh lệch nhỏ hơn khoảng tin cậy không có ý nghĩa và thứ hạng sát nhau có thể đảo khi đổi mẫu.",
    "fleurs": "**FLEURS có thể đã nằm trong dữ liệu huấn luyện hoặc đánh giá** của Whisper hoặc PhoWhisper; điều này chưa kiểm chứng được, nên số FLEURS có thể lạc quan.",
    "techtest": "**Transcript tech-test chưa kiểm chứng**: nhãn chuẩn có thể sai. Số câu mà mọi lượt plain chạy đủ đều sai nhiều là dấu hiệu nhãn sai, không phải bằng chứng.",
    "license": "**License**: tech-test là BY-NC, dùng cho đồ án thì được, nhưng nếu the company dùng thương mại thì cần pháp lý xem xét trước.",
    "digits": "**Chữ số và số đọc thành chữ**: Whisper có thể viết số bằng chữ trong khi bản chuẩn viết bằng chữ số (hoặc ngược lại), và chuẩn hoá giữ nguyên chữ số, nên câu có số bị tính lỗi dù đọc đúng.",
    "clean": "**Chỉ clean, chưa đo nhiễu**: hai bộ mới chỉ clean (âm thanh sạch), không có điều kiện nhiễu; chịu nhiễu chỉ có ở lượt ViMedCSS cũ.",
    "ascii": "**Quy tắc từ ASCII là heuristic**: từ tiếng Anh trùng với âm tiết tiếng Việt bị bỏ, và từ ASCII tiếng Việt không dấu hiếm gặp có thể bị giữ nhầm; độ đúng từ ASCII chỉ là chỉ báo thô.",
    "latency": "**Độ trễ** chỉ so được trong cùng nơi chạy: Groq qua mạng và Kaggle trên GPU dùng chung là hai phép đo khác bản chất.",
    "multiple": "**So sánh nhiều lần**: các khoảng tin cậy ghép cặp chưa được hiệu chỉnh, nên một số khác biệt rõ có thể là ngẫu nhiên.",
}

SELECT_NOTES = [
    "Báo cáo không chọn thay người dùng: bảng chỉ cho thấy thứ hạng trong từng cột, độ chắc chắn của khoảng cách giữa hai hạng liền kề, chi phí và đánh đổi. Quyết định thuộc về người dùng.",
    "Thứ hạng chỉ có nghĩa trong một cột (một bộ, một chế độ). Không cộng hay lấy trung bình thứ hạng giữa các cột.",
    "Khoảng cách chưa rõ nghĩa là hai model chưa tách được trên bộ đó với cỡ mẫu hiện có, không phải hai model bằng nhau.",
    "Cột ViMedCSS thuộc miền y khoa và lấy từ lượt chạy cũ; cột tech-test thuộc miền kỹ thuật nhưng transcript chưa kiểm chứng; cột FLEURS có thể lạc quan (xem cảnh báo).",
    "Groq API: không cần dựng hạ tầng và trả tiền theo lượng âm thanh nên chi phí tăng theo số giờ phỏng vấn; có luật tối thiểu cho mỗi request nên clip ngắn đắt hơn giá niêm yết; "
    "âm thanh phỏng vấn rời hệ thống của the company sang bên thứ ba; độ trễ phụ thuộc mạng và giới hạn tốc độ của gói; nhà cung cấp có thể đổi checkpoint sau tên model mà không báo.",
    "Tự chạy trên GPU (faster-whisper): không tốn phí API theo lượt gọi nhưng cần máy chủ GPU, vận hành, giám sát và mở rộng khi có nhiều phỏng vấn song song; ghim được phiên bản model; "
    "âm thanh ở lại hạ tầng của mình. Số đo ở đây chạy trên GPU miễn phí của Kaggle nên độ trễ chưa phản ánh máy chủ thật.",
    "Cùng một model Whisper chạy ở hai nơi (qua Groq và tự chạy) có thể cho số khác nhau vì bản model, lượng tử hoá và tham số giải mã khác nhau.",
]


# ---------- helpers ----------

def _clear(lo: float, hi: float) -> bool:
    return lo > 0 or hi < 0


def _entry(run: dict | None, group: str, expected: int | None, strict: bool) -> dict | None:
    """One run seen through one group. None = run absent. complete = group present, n == expected and (strict: no error records)."""
    if run is None:
        return None
    g = run.get(group)
    n = g["n"] if g else 0
    ok = g is not None and (expected is None or n == expected) and (not strict or run.get("errors", 0) == 0)
    return {"run": run, "grp": g, "n": n, "expected": expected, "complete": ok}


def _paired(raw_a: dict, raw_b: dict):
    """WER(a) - WER(b) with a paired bootstrap CI, paired by utterance id (not position); (point, lo, hi, n_common) or None."""
    ea = dict(zip(raw_a["ids"], zip(raw_a["err"], raw_a["n_words"])))
    eb = dict(zip(raw_b["ids"], raw_b["err"]))
    common = [i for i in ea if i in eb]
    if not common:
        return None
    # score.paired_delta_ci(x, y, n) returns WER(y) - WER(x): pass b first so the result is WER(a) - WER(b)
    pt, lo, hi = score.paired_delta_ci(np.array([eb[i] for i in common], float), np.array([ea[i][0] for i in common], float),
                                       np.array([ea[i][1] for i in common], float))
    return pt, lo, hi, len(common)


def _ci(d) -> str:
    return f"[{fmt(100 * d[1], 1, True)}; {fmt(100 * d[2], 1, True)}]"


def _order(names) -> list[str]:
    """Configs in report.CONFIG_ORDER then any others alphabetically; plain before it."""
    names = set(names)
    cfgs = report.CONFIG_ORDER + sorted({cfg_of(n) for n in names} - set(report.CONFIG_ORDER))
    return [f"{c}-{m}" for c in cfgs for m in MODES if f"{c}-{m}" in names]


def _usd_hour(run: str, r: dict) -> str:
    """USD per audio hour: Groq at its list price scaled by the billed/audio ratio (10 s minimum per request); Kaggle has no API cost."""
    host = host_of(run)
    if host == "Groq" and r.get("audio_s") and cfg_of(run) in report.PRICE:
        return f"${fmt(report.PRICE[cfg_of(run)] * r['billed_s'] / r['audio_s'], 3)}"
    if host == "Kaggle T4":
        return "$0,000 (không tính phí API)"
    return "n/a"


def _collect(new_scores: dict, warnings: list[str]) -> dict:
    """set -> {"facts", "entries": {run: entry}, "order": [run]}; sets without data are warned about and left out."""
    out = {}
    for s in SETS:
        data = (new_scores.get("sets") or {}).get(s)
        if not data or not data.get("facts"):
            warnings.append(f"Thiếu bộ {SET_INFO[s]['short']} trong runs/bo-moi/scores.json: bảng của bộ này để trống.")
            continue
        facts = data["facts"]
        entries = {r: _entry(v, f"{s}/clean", facts["utts"], True) for r, v in (data.get("runs") or {}).items()}
        for r in _order(entries):
            e = entries[r]
            if not e["complete"]:
                warnings.append(f"Lượt `{r}` ({SET_INFO[s]['short']}) CHƯA ĐỦ: {e['n']}/{facts['utts']} câu, {e['run'].get('errors', 0)} bản ghi lỗi. "
                                "Vẫn hiện trong bảng nhưng bị loại khỏi xếp hạng và khỏi so sánh ghép cặp.")
        out[s] = {"facts": facts, "entries": entries, "order": _order(entries)}
    return out


def _lab(run: str, e: dict) -> str:
    return label(run) + ("" if e["complete"] else " (CHƯA ĐỦ)")


# ---------- sections ----------

def sec_data(sets: dict) -> str:
    rows = [[SET_INFO[s]["name"], SET_INFO[s]["source"], SET_INFO[s]["license"], str(d["facts"]["utts"]), fmt(d["facts"]["minutes"], 1),
             SET_INFO[s]["sampling"], "chỉ clean"] for s, d in sets.items()]
    return table(["Bộ", "Nguồn", "License", "Số câu", "Số phút", "Cách lấy mẫu", "Điều kiện"], rows)


def sec_models(sets: dict) -> str:
    parts = []
    for s, d in sets.items():
        rows = []
        for r in d["order"]:
            e = d["entries"][r]
            g = e["grp"]
            lab = _lab(r, e)
            if g is None:  # every record errored: nothing to show but the label
                rows.append([lab] + ["n/a"] * 8 + [_usd_hour(r, e["run"])])
                continue
            raw, flt = g["raw"], g["filt"]
            lat = f"{fmt(g['latency_p50'], 2)} / {fmt(g['latency_p95'], 2)} ({host_of(r)})"
            rows.append([lab, f"{pct(raw['wer'])} [{pct(raw['wer_ci'][0])}-{pct(raw['wer_ci'][1])}]", pct(flt["wer"]), pct(raw["cer"]),
                         f"{pct(raw['ascii_acc'])} (n={raw['ascii_terms']})", pct(raw["empty"]), pct(g["false_drop"]), lat,
                         "n/a" if g.get("prompt_copy") is None else str(g["prompt_copy"]), _usd_hour(r, e["run"])])
        parts.append(f"### {SET_INFO[s]['name']}\n\n" + table(
            ["Cấu hình / chế độ", "WER thô (CI 95%)", "WER sau lọc", "CER", "Độ đúng từ ASCII (số từ)", "Rỗng", "Lọc nhầm (xoá thành rỗng)",
             "Độ trễ p50 / p95, giây (nơi chạy)", "Sao chép prompt (chế độ IT)", "USD / giờ âm thanh"], rows))
    hosts = list(dict.fromkeys(host_of(r) for d in sets.values() for r in d["order"]))
    notes = table(["Nơi chạy", "Cách đo độ trễ"], [[h, report.HOST_NOTE.get(h, "cách đo chưa mô tả")] for h in hosts])
    return ("\n\n".join(parts) + "\n\nĐộ trễ chỉ so được trong cùng một nơi chạy; mỗi nơi đo theo cách riêng:\n\n" + notes)


def sec_paired(sets: dict, warnings: list[str]) -> tuple[str, int]:
    """Paired deltas inside one set among complete runs: plain model A minus model B, and it minus plain per config."""
    rows = []

    def add(s, desc, ea, eb):
        d = _paired(ea["grp"]["raw"], eb["grp"]["raw"])
        if d is None:
            warnings.append(f"Bỏ so sánh `{desc}` ({SET_INFO[s]['short']}): hai lượt không có id chung.")
            return
        rows.append([SET_INFO[s]["short"], desc, pts(d[0]), _ci(d), "có" if _clear(d[1], d[2]) else "không", str(d[3])])

    for s, d in sets.items():
        ok = {r: e for r, e in d["entries"].items() if e["complete"]}
        plain = [r for r in d["order"] if r.endswith("-plain") and r in ok]
        for i, a in enumerate(plain):
            for b in plain[i + 1:]:
                add(s, f"plain: `{cfg_of(a)}` trừ `{cfg_of(b)}`", ok[a], ok[b])
        for r in d["order"]:
            if r.endswith("-it") and r in ok and f"{cfg_of(r)}-plain" in ok:
                add(s, f"`{cfg_of(r)}`: it trừ plain", ok[r], ok[f"{cfg_of(r)}-plain"])
    if not rows:
        return "Chưa có cặp lượt chạy đủ nào để so sánh ghép cặp.", 0
    return table(["Bộ", "So sánh (WER thô, A trừ B)", "Chênh lệch", "CI 95% ghép cặp", "Khác biệt rõ (CI không chứa 0)", "Số câu ghép"], rows), len(rows)


def sec_ascii(sets: dict) -> str:
    rules = table(["Quy tắc", "Nội dung (lấy từ score_sets.py)"], [
        ["Chỉ gồm", "chữ a-z và chữ số 0-9, sau `normalize`"],
        ["Có chữ cái", "ít nhất một chữ cái; số thuần như `2024` bị bỏ"],
        ["Giữ nếu", f"có chữ số, hoặc có một trong các chữ {', '.join(sorted(score_sets.FOREIGN_LETTERS))}, hoặc không phải âm tiết tiếng Việt không dấu"],
        ["Âm tiết Việt không dấu", f"[phụ âm đầu] + nguyên âm + [phụ âm cuối]; phụ âm đầu: {', '.join(score_sets.ONSETS)}; "
                                    f"nguyên âm: {', '.join(score_sets.NUCLEI)}; phụ âm cuối: {', '.join(score_sets.CODAS)}"],
        ["Độ đúng", "1 trừ CS-WER (căn chỉnh của score.cs_stats); không có từ nào được tính thì n/a, không phải 0 hay 1"],
    ])
    rows, tops = [], []
    for s, d in sets.items():
        f = d["facts"]
        kept, dropped = f["ascii_tokens_kept"], f["ascii_tokens_dropped"]
        rows.append([SET_INFO[s]["short"], str(kept), str(dropped), pct(kept / (kept + dropped)) if kept + dropped else "n/a"])
        for key, name in (("top_kept", "giữ"), ("top_dropped", "bỏ")):
            tops.append([SET_INFO[s]["short"], name, ", ".join(f"{w} ({c})" for w, c in f[key]) or "không có"])
    counts = table(["Bộ", "Số từ ASCII được giữ", "Số từ ASCII bị bỏ", "Tỉ lệ giữ"], rows)
    top = table(["Bộ", "Nhóm", f"{score_sets.TOP_N} từ thường gặp nhất (số lần)"], tops)
    return (f"{rules}\n\nGiới hạn: các từ tiếng Anh trùng với âm tiết tiếng Việt như git, in, net, mac, pin, ai bị bỏ, nên số từ được giữ thấp hơn số từ tiếng Anh thật.\n\n"
            f"{counts}\n\n{top}")


def _rank(entries: dict) -> list[tuple]:
    """Complete runs of MODELS by raw WER ascending: [(cfg, next_cfg | None, paired (a minus next) | None)]."""
    done = sorted((c for c in MODELS if entries.get(c) and entries[c]["complete"]), key=lambda c: entries[c]["grp"]["raw"]["wer"])
    out = []
    for i, c in enumerate(done):
        nxt = done[i + 1] if i + 1 < len(done) else None
        out.append((c, nxt, _paired(entries[c]["grp"]["raw"], entries[nxt]["grp"]["raw"]) if nxt else None))
    return out


def sec_selection(sets: dict, old: dict | None) -> str:
    cols = {}  # key -> {cfg: entry or None}
    for key, _, s, mode in COLUMNS:
        if s == "vimedcss":
            runs = (old or {}).get("runs", {})
            exp = (old or {}).get("facts", {}).get("speech_utts")
            cols[key] = {c: _entry(runs.get(f"{c}-{mode}"), "vimedcss/clean", exp, False) for c in MODELS}
        else:
            ents = sets[s]["entries"] if s in sets else {}
            cols[key] = {c: ents.get(f"{c}-{mode}") for c in MODELS}
    ranked = {k: _rank(v) for k, v in cols.items()}
    pos = {k: {c: (i, nxt, d) for i, (c, nxt, d) in enumerate(v)} for k, v in ranked.items()}

    def cell(key, c, absent):
        e = cols[key][c]
        if e is None:
            return absent
        if not e["complete"]:
            return "CHƯA ĐỦ (không xếp hạng)"
        i, nxt, d = pos[key][c]
        gap = "hạng cuối" if nxt is None and i else ("chỉ một model xếp hạng" if nxt is None else
              "không ghép được" if d is None else "cách hạng kế: " + ("rõ" if _clear(d[1], d[2]) else "chưa rõ"))
        return f"{pct(e['grp']['raw']['wer'])} (hạng {i + 1}/{len(ranked[key])}; {gap})"

    rows = [[f"`{c}`"] + [cell(k, c, "không có dữ liệu" if k == "vimedcss" else "chưa chạy") for k, *_ in COLUMNS] for c in MODELS]
    t_main = table(["Model (WER thô; hạng trong cột)"] + [h for _, h, *_ in COLUMNS], rows)

    gaps = []
    for key, head, *_ in COLUMNS:
        for i, (c, nxt, d) in enumerate(ranked[key]):
            if nxt and d:
                gaps.append([head, f"hạng {i + 1} `{c}` trừ hạng {i + 2} `{nxt}`", pts(d[0]), _ci(d), "rõ" if _clear(d[1], d[2]) else "chưa rõ", str(d[3])])
    t_gap = table(["Cột", "Hai hạng liền kề (WER thô)", "Chênh lệch", "CI 95% ghép cặp", "Khoảng cách", "Số câu ghép"], gaps) if gaps else "Chưa có hai model chạy đủ nào cùng một cột."

    old_runs = (old or {}).get("runs", {})
    hall = []
    for c in MODELS:
        ns = (old_runs.get(f"{c}-plain") or {}).get("nonspeech/clean")
        hall.append([f"`{c}`"] + (["không có dữ liệu"] * 2 if not ns else [
            f"{pct(ns['halluc_filt'])} ({round(ns['halluc_filt'] * ns['n'])}/{ns['n']})", f"{pct(ns['halluc_raw'])} ({round(ns['halluc_raw'] * ns['n'])}/{ns['n']})"]))
    t_hall = table(["Model (plain)", "Ảo giác trên clip không lời, sau lọc", "Ảo giác trên clip không lời, trước lọc"], hall)

    cost = []
    for c in MODELS:
        host = host_of(f"{c}-plain")
        listed = f"${fmt(report.PRICE[c], 3)}" if c in report.PRICE else "không có giá API, cần máy GPU"
        row = [f"`{c}`", HOW.get(host, host), listed]
        for key, _, s, mode in COLUMNS:
            e = cols[key][c]
            row.append(_usd_hour(f"{c}-{mode}", e["run"]) if e else "chưa chạy" if key != "vimedcss" else "không có dữ liệu")
        cost.append(row)
    t_cost = table(["Model", "Cách chạy", "Giá niêm yết USD / giờ (Groq)"] + [f"USD / giờ thực tính: {h}" for _, h, *_ in COLUMNS], cost)
    notes = "\n".join(f"- {n}" for n in SELECT_NOTES)
    return (f"{notes}\n\n### Thứ hạng trong từng bộ\n\nMỗi ô: WER thô, hạng trong cột trên số model chạy đủ, và khoảng cách tới hạng kế có rõ hay không theo CI ghép cặp.\n\n{t_main}\n\n"
            f"### Khoảng cách giữa hai hạng liền kề\n\n{t_gap}\n\n### Ảo giác trên clip không lời (ViMedCSS, lượt cũ)\n\n"
            f"Chỉ có ở lượt ViMedCSS cũ; hai bộ mới không có clip không lời.\n\n{t_hall}\n\n### Chi phí và cách chạy\n\n"
            f"USD thực tính của Groq cao hơn giá niêm yết khi clip ngắn, vì luật tối thiểu cho mỗi request; cột ViMedCSS tính trên cả lượt cũ (gồm điều kiện nhiễu và clip không lời).\n\n{t_cost}")


def sec_warnings(sets: dict, n_deltas: int) -> str:
    f = {s: d["facts"] for s, d in sets.items()}
    widths = [100 * (e["grp"]["raw"]["wer_ci"][1] - e["grp"]["raw"]["wer_ci"][0]) for d in sets.values() for e in d["entries"].values() if e["grp"] and e["complete"]]
    data = {
        "sample": "; ".join(f"{SET_INFO[s]['short']} {f[s]['utts']} câu" for s in sets)
                  + (f"; CI 95% của WER rộng {report.rng(widths, lambda v: fmt(v, 1))} điểm phần trăm" if widths else ""),
        "fleurs": f"FLEURS {f['fleurs']['utts']} câu" if "fleurs" in f else None,
        "license": "; ".join(f"{SET_INFO[s]['short']}: {SET_INFO[s]['license']}" for s in sets),
        "digits": "; ".join(f"{SET_INFO[s]['short']}: {pct(f[s]['digit_token_share'])} số từ của bản chuẩn có chữ số" for s in sets),
        "multiple": f"{n_deltas} khoảng tin cậy ghép cặp trong phần so sánh",
    }
    if "techtest" in sets:  # utterances every complete plain run gets wrong: only runs complete on the set, ids common to all of them
        d = sets["techtest"]
        raws = [e["grp"]["raw"] for r, e in d["entries"].items() if r.endswith("-plain") and e["complete"]]
        if raws:
            per = [{i: err / n for i, err, n in zip(r["ids"], r["err"], r["n_words"]) if n} for r in raws]
            common = set.intersection(*(set(p) for p in per))
            bad = sum(all(p[i] > LABEL_NOISE_WER for p in per) for i in common)
            data["techtest"] = (f"{bad}/{len(common)} câu có WER lớn hơn {fmt(100 * LABEL_NOISE_WER, 0)}% ở cả {len(raws)} lượt plain chạy đủ "
                                f"(ngưỡng do Claude chọn); chỉ là dấu hiệu nhãn sai")
        else:
            data["techtest"] = "chưa có lượt plain nào chạy đủ để đếm"
    lines = []
    for key, text in HAND_WARNINGS.items():
        lines.append(f"- {text}" + (f"\n   Số liệu: {data[key]}." if data.get(key) else ""))
    return "\n".join(lines)


# ---------- assembly ----------

def build(new_scores: dict, old_scores: dict | None, d: str) -> tuple[str, list[str]]:
    """Return (markdown, warnings)."""
    warnings: list[str] = []
    if old_scores is None:
        warnings.append("Không có runs/scores.json: cột ViMedCSS và bảng ảo giác ghi \"không có dữ liệu\".")
    else:
        missing = [m for m in MODELS if f"{m}-plain" not in old_scores.get("runs", {})]
        if missing:
            warnings.append("runs/scores.json không có lượt plain của: " + ", ".join(f"`{m}`" for m in missing) + ".")
    sets = _collect(new_scores, warnings)
    paired, n_deltas = sec_paired(sets, warnings)
    dates = sorted({x for dd in sets.values() for e in dd["entries"].values() for x in (e["run"].get("run_date") or {}).get("dates", [])})
    fw = (new_scores.get("meta") or {}).get("fw")
    dates_txt = f"Số liệu: ngày chạy ghi trong kết quả {', '.join(dates)}" if dates else ""
    dates_txt += (("; " if dates else "Số liệu: ") + f"ngày chạy Kaggle {fw['date']}") if fw and fw.get("date") else ""
    warn_md = ("\n".join(f"> CẢNH BÁO: {w}" for w in warnings) + "\n\n") if warnings else ""
    notes = "\n".join(f"- {n}" for n in HAND_NOTES)
    md = f"""# Kết quả benchmark STT: FLEURS và tech-test, {len(MODELS)} model ({d})

Báo cáo này thêm hai bộ test mới vào lượt ViMedCSS đã có. Ngày trong tiêu đề là ngày lập báo cáo, không phải ngày chạy. Mã nguồn: `ai-services/evaluation/stt/`
(`prepare.py`, `run_bo_moi.py`, `score_sets.py`, `report_bo_moi.py`). Mọi con số do code tính từ kết quả chạy; chữ viết tay không chứa số.
{dates_txt}

{warn_md}## Cách đọc

{notes}

## Dữ liệu từng bộ

{sec_data(sets)}

## Kết quả theo bộ

{sec_models(sets)}

## So sánh ghép cặp trong cùng một bộ

Mỗi hàng so sánh hai lượt trên cùng các câu của cùng một bộ, ghép theo id câu; chỉ lượt chạy đủ mới được so sánh.

{paired}

## Cách tính từ ASCII

{sec_ascii(sets)}

## Chọn STT cho VoxHire

{sec_selection(sets, old_scores)}

## Cảnh báo

{sec_warnings(sets, n_deltas)}
"""
    return md, warnings


def _load(path: Path):
    return json.loads(path.read_text()) if path.exists() else None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--date", default=date.today().isoformat())
    ap.add_argument("--force", action="store_true", help="overwrite an existing report")
    ap.add_argument("--new", type=Path, default=STT_DIR / "runs" / "bo-moi" / "scores.json")
    ap.add_argument("--old", type=Path, default=STT_DIR / "runs" / "scores.json")
    ap.add_argument("--out-dir", type=Path, default=report.DOC_DIR)
    args = ap.parse_args(argv)
    new = _load(args.new)
    if new is None:
        print(f"ERROR: không có {args.new}; chạy score_sets.py trước.", file=sys.stderr)
        return 1
    out = args.out_dir / f"ket-qua-{args.date}-bo-moi.md"
    if out.exists() and not args.force:
        print(f"ERROR: {out} đã có; dùng --force để ghi đè.", file=sys.stderr)
        return 1
    md, warnings = build(new, _load(args.old), args.date)
    for w in warnings:
        print(f"WARNING: {w}", file=sys.stderr)
    args.out_dir.mkdir(parents=True, exist_ok=True)
    out.write_text(md)
    print(out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
