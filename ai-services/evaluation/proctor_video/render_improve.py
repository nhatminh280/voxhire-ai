"""Markdown tables of the 04/12 improvement runs (`improve_cv`, `audio_eval`), so that every number of the report is produced
by code. Reads the result jsons; prints the tables.

  .venv/bin/python -m evaluation.proctor_video.render_improve --cv runs/2026-12-04-cai-thien-cv.json \
      --single runs/2026-12-04-cai-thien-tung-bo.json --audio runs/2026-12-04-am-thanh-khuech-dai.json \
      --audio-raw runs/2026-12-04-am-thanh-goc.json
"""
import argparse
import json
from pathlib import Path
from typing import Sequence

DETECTORS = ("browser_gaze", "browser_faces", "server_gaze", "server_faces", "server_phone", "system")
CONFIG_CAPS = ("5", "6", "8.64")


def _f(x, nd: int = 3) -> str:
    return "–" if x is None else (f"{x:.{nd}f}".replace(".", ","))


def _ci(d: dict) -> str:
    return f"{_f(d['diff'])} [{_f(d['ci95'][0])}; {_f(d['ci95'][1])}]"


def curve(r: dict) -> str:
    b = r["before"]["system"]["all"]
    lines = ["| Giới hạn đặt | Báo nhầm /10 phút đo được | Precision | Recall | F1 | Trúng | Vượt ngẫu nhiên | Δ F1 so với mốc [khoảng tin cậy 95%] | Δ recall | Δ báo nhầm |",
             "|---|---|---|---|---|---|---|---|---|---|",
             f"| **mốc hiện tại** | {_f(b['interval']['false_per_10min'], 2)} | {_f(b['interval']['precision'])} | {_f(b['interval']['recall'])} | "
             f"{_f(b['interval']['f1'])} | {b['interval']['hits']}/{b['interval']['intervals']} | +{b['interval']['hits'] - b['chance']['chance_median']:.0f} | – | – | – |"]
    for cap, c in r["caps"].items():
        s = c["out_of_fold"]["system"]["all"]
        i, bt = s["interval"], c["bootstrap_vs_before"]["metrics"]
        lines.append(f"| ≤ {cap.replace('.', ',')} | {_f(i['false_per_10min'], 2)} | {_f(i['precision'])} | {_f(i['recall'])} | {_f(i['f1'])} | "
                     f"{i['hits']}/{i['intervals']} | +{i['hits'] - s['chance']['chance_median']:.0f} | {_ci(bt['f1'])} | {_ci(bt['recall'])} | {_ci(bt['false_per_10min'])} |")
    return "\n".join(lines)


def per_detector(r: dict) -> str:
    lines = ["| Bộ phát hiện | Bản | Precision | Recall | F1 | Báo nhầm /10 phút | Số mốc |", "|---|---|---|---|---|---|---|"]

    def row(det: str, label: str, i: dict) -> str:
        name = f"**{det}**" if det == "system" else det
        return (f"| {name} | {label} | {_f(i['precision'])} | {_f(i['recall'])} | {_f(i['f1'])} | "
                f"{_f(i['false_per_10min'], 2)} | {i['events']} |")

    for d in DETECTORS:
        lines.append(row(d, "mốc hiện tại", r["before"][d]["all"]["interval"]))
        for cap in CONFIG_CAPS:
            lines.append(row(d, f"giới hạn {cap.replace('.', ',')}", r["caps"][cap]["out_of_fold"][d]["all"]["interval"]))
    return "\n".join(lines)


def by_type(r: dict) -> str:
    types = list(r["before"]["system"]["all"]["recall_by_type"])
    lines = ["| Bản | " + " | ".join(f"loại {t}" for t in types) + " |", "|---|" + "---|" * len(types)]
    def row(name, rt):
        return f"| {name} | " + " | ".join(f"{rt[t]['hits']}/{rt[t]['total']} ({rt[t]['recall'] * 100:.0f}%)" for t in types) + " |"
    lines.append(row("mốc hiện tại", r["before"]["system"]["all"]["recall_by_type"]))
    for cap in CONFIG_CAPS:
        lines.append(row(f"giới hạn {cap.replace('.', ',')}", r["caps"][cap]["out_of_fold"]["system"]["all"]["recall_by_type"]))
    return "\n".join(lines)


def frames(r: dict) -> str:
    lines = ["| Bản | Frame P | Frame R | Frame F1 | Độ chính xác |", "|---|---|---|---|---|"]
    def row(name, f):
        return f"| {name} | {_f(f['precision'])} | {_f(f['recall'])} | {_f(f['f1'])} | {_f(f['accuracy'])} |"
    lines.append(row("mốc hiện tại", r["before"]["system"]["all"]["frame"]))
    for cap in CONFIG_CAPS:
        lines.append(row(f"giới hạn {cap.replace('.', ',')}", r["caps"][cap]["out_of_fold"]["system"]["all"]["frame"]))
    return "\n".join(lines)


def groups(r: dict, cap: str = "6") -> str:
    lines = ["| Nhóm | Bản | Precision | Recall | F1 | Báo nhầm /10 phút |", "|---|---|---|---|---|---|"]
    for g, name in (("actor", "diễn viên"), ("real", "sinh viên thật")):
        for label, i in (("mốc hiện tại", r["before"]["system"][g]["interval"]), (f"giới hạn {cap.replace('.', ',')}", r["caps"][cap]["out_of_fold"]["system"][g]["interval"])):
            lines.append(f"| {name} | {label} | {_f(i['precision'])} | {_f(i['recall'])} | {_f(i['f1'])} | {_f(i['false_per_10min'], 2)} |")
    return "\n".join(lines)


def configs(r: dict) -> str:
    names = {"bg": "browser_gaze", "bf": "browser_faces", "sg": "server_gaze", "sf": "server_faces", "sp": "server_phone"}
    lines = ["| Bộ | Hiện tại | " + " | ".join(f"Chọn trên 24 người, giới hạn {c.replace('.', ',')}" for c in CONFIG_CAPS) + " |", "|---|---|" + "---|" * len(CONFIG_CAPS)]
    for k, n in names.items():
        cells = [r["caps"][c]["final_config"][k] for c in CONFIG_CAPS]
        lines.append(f"| {n} | {r['today_config'][k]['label']} | " + " | ".join("**tắt**" if x["off"] else x["label"] for x in cells) + " |")
    lines.append("| *trong mẫu 24 người* | P " + f"{_f(r['before']['system']['all']['interval']['precision'])} / R {_f(r['before']['system']['all']['interval']['recall'])} / F1 {_f(r['before']['system']['all']['interval']['f1'])} / báo nhầm {_f(r['before']['system']['all']['interval']['false_per_10min'], 2)} | "
                 + " | ".join(f"P {_f(i['precision'])} / R {_f(i['recall'])} / F1 {_f(i['f1'])} / báo nhầm {_f(i['false_per_10min'], 2)}"
                              for i in (r["caps"][c]["final_in_sample"]["system"]["all"]["interval"] for c in CONFIG_CAPS)) + " |")
    return "\n".join(lines)


def stability(r: dict, cap: str = "6") -> str:
    names = {"bg": "browser_gaze", "bf": "browser_faces", "sg": "server_gaze", "sf": "server_faces", "sp": "server_phone"}
    lines = ["| Bộ | " + " | ".join(f"Nhóm {f['fold']}" for f in r["caps"][cap]["per_fold"]) + " |", "|---|" + "---|" * len(r["caps"][cap]["per_fold"])]
    for k, n in names.items():
        lines.append(f"| {n} | " + " | ".join("**tắt**" if f["config"][k]["off"] else f["config"][k]["label"] for f in r["caps"][cap]["per_fold"]) + " |")
    return "\n".join(lines)


def single(s: dict) -> str:
    lines = ["| Bộ | Giới hạn báo nhầm của riêng bộ | Hiện tại: P / R / F1 / báo nhầm | Kiểm chéo: P / R / F1 / báo nhầm | Cấu hình chọn ở 4 nhóm |", "|---|---|---|---|---|"]
    for comp, rows in s.items():
        for r in rows:
            b, a = r["before"], r["after_out_of_fold"]
            opts = "; ".join("tắt" if p["off"] else p["option"] for p in r["per_fold"])
            lines.append(f"| {comp} | {_f(r['cap'], 2)} | {_f(b['precision'])} / {_f(b['recall'])} / {_f(b['f1'])} / {_f(b['false_per_10min'], 2)} | "
                         f"{_f(a['precision'])} / {_f(a['recall'])} / {_f(a['f1'])} / {_f(a['false_per_10min'], 2)} | {opts} |")
    return "\n".join(lines)


def align(a: dict) -> str:
    lines = ["| Người | Độ dài wav (s) | Độ dài video (s) | Lệch (s) | Mốc tiếng nói | Tiếng nói trong khoảng nhãn khi không dời | khi dời 10 s | khi dời 30 s | khi dời 120 s |", "|---|---|---|---|---|---|---|---|---|"]
    for x in a["align"]:
        sh = x["speech_inside_labelled_share_when_moved_by_s"]
        lines.append(f"| {x['subject']} | {x['wav_s']} | {x['video_s']} | {x['diff_s']} | {x['speech_events']} ({x['speech_event_s']} s) | "
                     f"{_f(sh['+0'])} | {_f(sh['+10'])} | {_f(sh['+30'])} | {_f(sh['+120'])} |")
    return "\n".join(lines)


def audio_alone(a: dict) -> str:
    lines = ["| Cấu hình (ngưỡng VAD, tối thiểu, gộp) | Số mốc | Precision | Recall | F1 | Báo nhầm /10 phút | Vượt ngẫu nhiên | Recall loại 1 | loại 2 | loại 3 | loại 5 | loại 6 |", "|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for k, g in a["grid"].items():
        if not (g["today"] or k in ("on0.3_min1_merge1", "on0.5_min1_merge1", "on0.5_min3_merge3", "on0.7_min3_merge3")):
            continue
        rt = g["recall_by_type"]
        cfg = f"{g['config'][0]:g} / {g['config'][1]:g} s / {g['config'][2]:g} s" + (" **(sản phẩm)**" if g["today"] else "")
        lines.append(f"| {cfg} | {g['events']} | {_f(g['precision'])} | {_f(g['recall'])} | {_f(g['f1'])} | {_f(g['false_per_10min'], 2)} | "
                     f"+{g['chance']['excess']:g} (p = {_f(g['chance']['p_one_sided'])}) | " + " | ".join(f"{rt[t]['hits']}/{rt[t]['total']}" for t in ("1", "2", "3", "5", "6")) + " |")
    return "\n".join(lines)


def audio_system(a: dict) -> str:
    lines = ["| Hệ thống video | Bản | Precision | Recall | F1 | Báo nhầm /10 phút | Trúng | Δ F1 [khoảng tin cậy 95%] | Δ recall |", "|---|---|---|---|---|---|---|---|---|"]
    for key, name in (("system_today", "luật hiện tại"), ("system_tuned", "cấu hình cách 1 (giới hạn 6)")):
        if key not in a:
            continue
        s = a[key]
        for label, x in (("không âm thanh", s["without_audio"]), ("thêm âm thanh (ngưỡng sản phẩm 0,5 / 2 s / 3 s)", s["with_audio_today_config"]),
                         ("thêm âm thanh, chọn ngưỡng bỏ-một-người", s["with_audio_leave_one_out"]["result"])):
            extra = ["–", "–"]
            if label.startswith("thêm âm thanh, chọn"):
                bt = s["bootstrap_with_vs_without"]["metrics"]
                extra = [_ci(bt["f1"]), _ci(bt["recall"])]
            lines.append(f"| {name} | {label} | {_f(x['precision'])} | {_f(x['recall'])} | {_f(x['f1'])} | {_f(x['false_per_10min'], 2)} | {x['hits']}/{x['intervals']} | {extra[0]} | {extra[1]} |")
    return "\n".join(lines)


def audio_by_type(a: dict, key: str = "system_today") -> str:
    s = a[key]
    types = list(s["without_audio"]["recall_by_type"])
    lines = ["| Bản | " + " | ".join(f"loại {t}" for t in types) + " |", "|---|" + "---|" * len(types)]
    for label, x in (("không âm thanh", s["without_audio"]), ("thêm âm thanh (bỏ-một-người)", s["with_audio_leave_one_out"]["result"])):
        lines.append(f"| {label} | " + " | ".join(f"{x['recall_by_type'][t]['hits']}/{x['recall_by_type'][t]['total']}" for t in types) + " |")
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--cv", type=Path, required=True)
    ap.add_argument("--single", type=Path)
    ap.add_argument("--audio", type=Path)
    ap.add_argument("--audio-raw", type=Path)
    a = ap.parse_args(argv)
    r = json.loads(a.cv.read_text())
    sections = [("CURVE", curve(r)), ("PER_DETECTOR", per_detector(r)), ("BY_TYPE", by_type(r)), ("FRAMES", frames(r)), ("GROUPS", groups(r)),
                ("CONFIGS", configs(r)), ("STABILITY", stability(r))]
    if a.single:
        sections.append(("SINGLE", single(json.loads(a.single.read_text()))))
    for path, tag in ((a.audio, "GAIN"), (a.audio_raw, "RAW")):
        if path:
            x = json.loads(path.read_text())
            sections += [(f"AUDIO_{tag}_ALIGN", align(x)), (f"AUDIO_{tag}_ALONE", audio_alone(x)), (f"AUDIO_{tag}_SYSTEM", audio_system(x)),
                         (f"AUDIO_{tag}_BY_TYPE", audio_by_type(x))]
    for name, text in sections:
        print(f"<!-- {name} -->\n{text}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
