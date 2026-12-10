"""Measure proctoring on real VoxHire sessions: false marks on honest sessions, recall on scripted-cheat sessions.

Reads only what HR can read through the backend API (the integrity events of a phase and the phase's start / end); never
frames, audio or names. The script and the label format are in
ai-services/__document__/proctor-video/kich-ban-do-that.md.

Inputs
  --manifest  a JSON list, one entry per session:
              {"sid": "<phase session id>", "case": "<case id>", "kind": "honest" | "cheat",
               "labels": "<path to the labels CSV, cheat sessions only>", "who": "A", "device": "laptop 1", "note": ""}
  --base-url  the app's URL (e.g. https://<host> or http://localhost:5180); the API is under /api
  Auth: VOXHIRE_HR_TOKEN, or VOXHIRE_HR_EMAIL + VOXHIRE_HR_PASSWORD (read from the environment, never printed or saved).
  --save DIR  keep what was fetched (events and phase times only) as JSON, to re-run offline with --from DIR.

Labels CSV (cheat sessions): `start,end,action[,note]`, times as M:SS or seconds from the moment the OA started (the
stopwatch starts when the test screen appears). Actions and the kinds that count as catching them: see ACTION_KINDS.

Metrics (a mark = an integrity event; "counted" = counted, not stale, not taken back by the server check, as the report):
  honest sessions: counted marks per 10 minutes = false marks, by kind and by source (browser / server / worker)
  cheat sessions:  recall per action = labelled actions with a counted mark of an expected kind within +-TOL_S;
                   precision = counted marks touching a label (+-TOL_S) / counted marks; false marks outside labels per
                   10 minutes of label-free time; listed (uncounted) marks reported apart
"""
import argparse
import csv
import json
import os
import sys
import urllib.parse
import urllib.request
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Iterable, Sequence

TOL_S = 3.0
# label action -> event kinds that count as catching it (a gaze_away with reason "eyes" is listed, never counted)
ACTION_KINDS = {
    "quay_mat": {"gaze_away"},
    "nhin_xuong": {"gaze_away", "gaze_down_sustained"},
    "liec_mat": {"gaze_away"},
    "roi_camera": {"gaze_away", "face_absent"},
    "nguoi_thu_hai": {"multiple_faces"},
    "dien_thoai": {"phone_detected"},
    "chuyen_tab": {"tab_switch"},
    "chuyen_tab_nhanh": {"tab_switch"},
    "dan_code": {"paste_large", "code_paste"},
    "man_hinh_2": {"secondary_monitor"},
    "phim_tat": {"key_shortcut"},
}


@dataclass(frozen=True)
class Mark:
    kind: str
    start: float  # seconds from the OA start
    end: float
    counted: bool
    source: str  # browser | server | worker
    reason: str


@dataclass(frozen=True)
class Label:
    start: float
    end: float
    action: str


def _ts(iso: str | None) -> float | None:
    return datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp() if iso else None


def parse_time(s: str) -> float:
    s = s.strip()
    if ":" in s:
        m, sec = s.split(":", 1)
        return int(m) * 60 + float(sec)
    return float(s)


def read_labels(path: Path) -> list[Label]:
    out = []
    with open(path, newline="", encoding="utf-8") as fh:
        for row in csv.reader(fh):
            if not row or row[0].strip().startswith("#") or row[0].strip().lower() == "start":
                continue
            action = row[2].strip()
            if action not in ACTION_KINDS:
                raise ValueError(f"{path.name}: unknown action {action!r} (known: {', '.join(sorted(ACTION_KINDS))})")
            out.append(Label(parse_time(row[0]), parse_time(row[1]), action))
    return out


def effective_counted(e: dict) -> bool:
    """As the report counts (services.integrity_counts + evaluator.server_rejected)."""
    d = e.get("details") or {}
    if not e.get("counted") or d.get("stale") or d.get("duplicate_of"):
        return False
    if d.get("source") == "server":
        return True
    rejected = ((e["kind"] == "multiple_faces" and bool(d.get("server_static")))
                or (e["kind"] in ("gaze_away", "multiple_faces") and d.get("server_check") == "not_seen"))
    return not rejected


def to_marks(events: Iterable[dict], t0: float, t_end: float) -> list[Mark]:
    out = []
    for e in events:
        s = _ts(e.get("started_at"))
        if s is None:
            continue
        end = _ts(e.get("ended_at")) or s
        src = (e.get("details") or {}).get("source") or "browser"
        src = "worker" if src == "orchestrator" else src
        if end < t0 - TOL_S or s > t_end + TOL_S:
            continue
        out.append(Mark(e["kind"], s - t0, end - t0, effective_counted(e), src, (e.get("details") or {}).get("reason", "")))
    return out


def near(m: Mark, lab: Label, tol: float = TOL_S) -> bool:
    return m.start <= lab.end + tol and m.end >= lab.start - tol


def score_honest(marks: Sequence[Mark], minutes: float) -> dict:
    counted = [m for m in marks if m.counted]
    return {"minutes": round(minutes, 1), "counted": len(counted),
            "false_per_10min": round(len(counted) / (minutes / 10), 2) if minutes else None,
            "by_kind": dict(Counter(m.kind for m in counted)), "by_source": dict(Counter(m.source for m in counted)),
            "listed": dict(Counter(m.kind for m in marks if not m.counted))}


def score_cheat(marks: Sequence[Mark], labels: Sequence[Label], minutes: float) -> dict:
    counted = [m for m in marks if m.counted]
    per_action = defaultdict(lambda: [0, 0])
    any_hit = 0
    for lab in labels:
        hit = any(near(m, lab) and m.kind in ACTION_KINDS[lab.action] for m in counted)
        per_action[lab.action][0] += hit
        per_action[lab.action][1] += 1
        any_hit += any(near(m, lab) for m in counted)
    on_label = [m for m in counted if any(near(m, lab) for lab in labels)]
    off = [m for m in counted if m not in on_label]
    label_s = sum(lab.end - lab.start + 2 * TOL_S for lab in labels)
    free_min = max(0.0, minutes - label_s / 60)
    return {"minutes": round(minutes, 1), "labels": len(labels),
            "recall_expected_kind": round(sum(v[0] for v in per_action.values()) / len(labels), 3) if labels else None,
            "recall_any_mark": round(any_hit / len(labels), 3) if labels else None,
            "precision": round(len(on_label) / len(counted), 3) if counted else None,
            "false_per_10min": round(len(off) / (free_min / 10), 2) if free_min else None,
            "per_action": {k: {"hits": h, "total": n} for k, (h, n) in sorted(per_action.items())},
            "false_by_kind": dict(Counter(m.kind for m in off)),
            "listed": dict(Counter(m.kind for m in marks if not m.counted))}


# ── fetching ─────────────────────────────────────────────────────────────────

def _get(base: str, path: str, token: str) -> dict:
    req = urllib.request.Request(base.rstrip("/") + "/api" + path, headers={"Authorization": f"Bearer {token}"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def login(base: str) -> str:
    tok = os.environ.get("VOXHIRE_HR_TOKEN")
    if tok:
        return tok
    email, pw = os.environ.get("VOXHIRE_HR_EMAIL"), os.environ.get("VOXHIRE_HR_PASSWORD")
    if not (email and pw):
        raise SystemExit("set VOXHIRE_HR_TOKEN, or VOXHIRE_HR_EMAIL and VOXHIRE_HR_PASSWORD")
    body = json.dumps({"email": email, "password": pw}).encode()
    req = urllib.request.Request(base.rstrip("/") + "/api/auth/login", data=body,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)["token"]


def phase_window(case: dict, sid: str) -> tuple[float, float]:
    """(start, end) of the phase: the OA's own start / submit when there is one, else the phase's."""
    s = next(x for x in case["sessions"] if x["id"] == sid)
    oa = s.get("oa") or {}
    start = _ts(oa.get("started_at")) or _ts(s.get("started_at"))
    end = _ts(oa.get("submitted_at")) or _ts(s.get("ended_at"))
    if start is None or end is None:
        raise ValueError(f"session {sid}: no start or end time yet (finished?)")
    return start, end


def fetch(base: str, entries: Sequence[dict], token: str) -> dict:
    out = {}
    for e in entries:
        case = _get(base, f"/cases/{urllib.parse.quote(e['case'])}", token)
        integ = _get(base, f"/room/{urllib.parse.quote(e['sid'])}/integrity", token)
        start, end = phase_window(case, e["sid"])
        out[e["sid"]] = {"start": start, "end": end, "events": integ.get("events", []),
                         "proctored": integ.get("proctored")}
    return out


# ── report ───────────────────────────────────────────────────────────────────

def evaluate(entries: Sequence[dict], data: dict, root: Path) -> dict:
    honest, cheat = [], []
    for e in entries:
        d = data[e["sid"]]
        marks = to_marks(d["events"], d["start"], d["end"])
        minutes = (d["end"] - d["start"]) / 60
        if e["kind"] == "honest":
            honest.append({**{k: e.get(k) for k in ("sid", "who", "device", "note")}, **score_honest(marks, minutes)})
        else:
            labels = read_labels((root / e["labels"]).expanduser())
            cheat.append({**{k: e.get(k) for k in ("sid", "who", "device", "note")}, **score_cheat(marks, labels, minutes)})
    summary = {}
    if honest:
        mins = sum(h["minutes"] for h in honest)
        kinds, srcs = Counter(), Counter()
        for h in honest:
            kinds.update(h["by_kind"])
            srcs.update(h["by_source"])
        summary["honest"] = {"sessions": len(honest), "minutes": round(mins, 1),
                             "false_per_10min": round(sum(h["counted"] for h in honest) / (mins / 10), 2) if mins else None,
                             "false_per_10min_by_kind": {k: round(v / (mins / 10), 2) for k, v in kinds.most_common()},
                             "by_source": dict(srcs)}
    if cheat:
        per = defaultdict(lambda: [0, 0])
        for c in cheat:
            for k, v in c["per_action"].items():
                per[k][0] += v["hits"]
                per[k][1] += v["total"]
        labels = sum(c["labels"] for c in cheat)
        summary["cheat"] = {"sessions": len(cheat), "labels": labels,
                            "recall_expected_kind": round(sum(v[0] for v in per.values()) / labels, 3) if labels else None,
                            "recall_by_action": {k: f"{h}/{n}" for k, (h, n) in sorted(per.items())}}
    return {"honest": honest, "cheat": cheat, "summary": summary, "tolerance_s": TOL_S}


def render(res: dict) -> str:
    s = res["summary"]
    lines = ["# Đo giám sát trên buổi VoxHire thật", ""]
    if "honest" in s:
        h = s["honest"]
        lines += [f"**Buổi trung thực:** {h['sessions']} buổi, {h['minutes']} phút. **Báo nhầm (mốc được tính): "
                  f"{h['false_per_10min']} / 10 phút**.", "", "| Loại mốc | Báo nhầm / 10 phút |", "|---|---|"]
        lines += [f"| {k} | {v} |" for k, v in h["false_per_10min_by_kind"].items()] or ["| (không có) | 0 |"]
        lines += ["", "| Buổi | Ai | Thiết bị | Phút | Mốc tính | Báo nhầm / 10 phút | Chỉ liệt kê |", "|---|---|---|---|---|---|---|"]
        lines += [f"| {x['sid'][:8]} | {x['who']} | {x['device']} | {x['minutes']} | {x['counted']} | {x['false_per_10min']} | "
                  f"{x['listed']} |" for x in res["honest"]]
    if "cheat" in s:
        c = s["cheat"]
        lines += ["", f"**Buổi gian lận theo kịch bản:** {c['sessions']} buổi, {c['labels']} hành vi. **Recall (đúng loại mốc): "
                  f"{c['recall_expected_kind']}**.", "", "| Hành vi | Bắt được |", "|---|---|"]
        lines += [f"| {k} | {v} |" for k, v in c["recall_by_action"].items()]
        lines += ["", "| Buổi | Ai | Recall đúng loại | Recall mốc bất kỳ | Precision | Báo nhầm ngoài nhãn / 10 phút |",
                  "|---|---|---|---|---|---|"]
        lines += [f"| {x['sid'][:8]} | {x['who']} | {x['recall_expected_kind']} | {x['recall_any_mark']} | {x['precision']} | "
                  f"{x['false_per_10min']} |" for x in res["cheat"]]
    lines += ["", f"Dung sai thời gian: ± {res['tolerance_s']} s."]
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--manifest", type=Path, required=True)
    ap.add_argument("--base-url")
    ap.add_argument("--save", type=Path, help="keep the fetched events + phase times here (JSON)")
    ap.add_argument("--from", dest="from_dir", type=Path, help="re-run offline from a --save directory")
    ap.add_argument("--out", type=Path, help="write the results JSON here")
    a = ap.parse_args(argv)
    entries = json.loads(a.manifest.read_text(encoding="utf-8"))
    if a.from_dir:
        data = json.loads((a.from_dir / "fetched.json").read_text(encoding="utf-8"))
    else:
        if not a.base_url:
            ap.error("--base-url is needed unless --from is given")
        data = fetch(a.base_url, entries, login(a.base_url))
        if a.save:
            a.save.mkdir(parents=True, exist_ok=True)
            (a.save / "fetched.json").write_text(json.dumps(data, indent=1), encoding="utf-8")
    res = evaluate(entries, data, a.manifest.parent)
    print(render(res))
    if a.out:
        a.out.parent.mkdir(parents=True, exist_ok=True)
        a.out.write_text(json.dumps(res, indent=1, ensure_ascii=False), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
