"""Plain-text (Markdown) tables from the output of replay.build_output. Numbers only."""
from collections import defaultdict


def _f(v, nd=2, pct=False):
    if v is None:
        return "-"
    return f"{v * 100:.0f}%" if pct else f"{v:.{nd}f}"


def _recall(m: dict, t: str | None = None, long: bool = False) -> str:
    table = m["per_type_long" if long else "per_type"]
    if t is None:
        hits, total = sum(c["hits"] for c in table.values()), sum(c["total"] for c in table.values())
    else:
        hits, total = (table[t]["hits"], table[t]["total"]) if t in table else (0, 0)
    return f"{hits}/{total}" if total else "-"


def _types(out: dict) -> list[str]:
    return sorted({t for g in out["pooled"].values() for k in ("old", "new") for t in g[k]["per_type"]})


def _table(head: list[str], rows: list[list]) -> str:
    lines = ["| " + " | ".join(head) + " |", "|" + "|".join("---" for _ in head) + "|"]
    lines += ["| " + " | ".join(str(c) for c in r) + " |" for r in rows]
    return "\n".join(lines)


def _kind_type(videos: list[dict], key: str) -> dict:
    tot: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for v in videos:
        for t, kinds in v[key].items():
            for k, n in kinds.items():
                tot[t][k] += n
    return tot


def vids_of_group(out: dict, g: str) -> list[dict]:
    names = set(out["pooled"][g]["subjects"])
    return [v for v in out["videos"] if v["name"] in names]


def render(out: dict) -> str:
    lines = [f"commit {out['commit']}{' (+uncommitted changes)' if out.get('dirty') else ''}, {out['date']}, args {out['args']}"]
    if out["skipped"]:
        lines.append(f"skipped: {out['skipped']}")
    types = _types(out)
    for g, p in out["pooled"].items():
        n_gt = {t: p["new"]["per_type"].get(t, {}).get("total", 0) for t in types}
        lines += ["", f"## {g}: {', '.join(p['subjects'])}", f"gt intervals per type: {n_gt}; honest time {p['new']['honest_s']:.0f} s"]
        head = ["", "all"] + [f"type {t}" for t in types] + ["all >=5 s", "false/10 min", "median delay s"]
        rows = []
        for name, key in (("old (proctor.js port, faithful: landmarker presence)", "old"),
                          ("old (first port: detector face counts as present)", "old_blazeface"),
                          ("new (server rules)", "new"), ("what-if: new + gaze_down counted", "new_down")):
            m = p[key]
            rows.append([name, _recall(m)] + [_recall(m, t) for t in types]
                        + [_recall(m, long=True), _f(m["false_per_10min"]), _f(m["median_offset_s"])])
        lines.append(_table(head, rows))
        lines.append(f"false events by kind: old {p['old']['false_by_kind']}; old first port {p['old_blazeface']['false_by_kind']}; "
                     f"new {p['new']['false_by_kind']}")
        if p.get("chance"):
            crow = []
            for name, key in (("old (faithful)", "old"), ("old (first port)", "old_blazeface"), ("new", "new"),
                              ("what-if new + gaze_down", "new_down")):
                c = p["chance"][key]
                crow.append([name, f"{c['actual']}/{c['total']}", f"{c['chance_median']:g} ({c['chance_p10']}-{c['chance_p90']})",
                             c["p_one_sided"]])
            lines.append(f"chance level of the recall: events shifted at random ({p['chance']['new']['n']} draws per variant)")
            lines.append(_table(["variant", "real hits", "chance median (p10-p90)", "P(chance >= real)"], crow))
        src = {"old": defaultdict(lambda: defaultdict(int)), "new": defaultdict(lambda: defaultdict(int))}
        for v in vids_of_group(out, g):
            for key in ("old", "new"):
                for t, kinds in v[f"sources_{key}"].items():
                    for k, n in kinds.items():
                        src[key][t][k] += n
        per_kind: dict[str, dict[str, int]] = defaultdict(lambda: {"events": 0, "hit_intervals": 0})
        for v in vids_of_group(out, g):
            for k, c in v["events_new"].items():
                per_kind[k]["events"] += c["counted"]
            for kinds in v["kinds_new_counted"].values():
                for k, n in kinds.items():
                    per_kind[k]["hit_intervals"] += n
        false = p["new"]["false_by_kind"]
        lines.append("new, per kind: " + "; ".join(
            f"{k}: {c['events']} counted events, {false.get(k, 0)} false, hits {c['hit_intervals']} intervals"
            for k, c in sorted(per_kind.items()) if c["events"] or c["hit_intervals"]))
        for key in ("old", "new"):
            lines.append(f"hits by the kinds that produced them, {key}: " + "; ".join(
                f"type {t}: {dict(sorted(k.items()))}" for t, k in sorted(src[key].items())))
    vids = out["videos"]
    if vids:
        lines += ["", "## per video: recall (all intervals) and false events per 10 min, old (faithful) | new"]
        rows = [[v["name"], v["group"], f"{v['video_s'] / 60:.1f}", _recall(v["old"]), _recall(v["new"]),
                 _f(v["old"]["false_per_10min"]), _f(v["new"]["false_per_10min"])] for v in vids]
        lines.append(_table(["video", "group", "min", "recall old", "recall new", "false/10 min old", "false/10 min new"], rows))
        lines += ["", "## intervals seen by detector kind (counted or not; intervals with an event of that kind within the tolerance)"]
        for key in ("kinds_old", "kinds_new"):
            kt = _kind_type(vids, key)
            lines.append(f"{key}: " + "; ".join(f"type {t}: {dict(sorted(k.items()))}" for t, k in sorted(kt.items())))
        diffs = [(v["name"], v["diff_vs_default"]) for v in vids if v.get("diff_vs_default")]
        if diffs:
            lines += ["", "## hits lost / gained against the default rules (by interval type: kinds that hit)"]
            for name, d in diffs:
                lines.append(f"{name}: lost {d['lost']}; gained {d['gained']}")
        lines += ["", "## events in honest time, per video (counted/uncounted)"]
        for v in vids:
            lines.append(f"{v['name']} new: {v['diag']['events_new_in_honest']}  old: {v['diag']['events_old_in_honest']}")
    for spec, rows in out["sweeps"].items():
        lines += ["", f"## sweep {spec} (new rules; pooled over all videos)"]
        head = ["value", "all", "chance median (P)"] + [f"type {t}" for t in types] + ["false/10 min", "false by kind"]
        body = []
        for r in rows:
            m = r["all"]
            c = r.get("chance")
            body.append([f"{r['value']}{' *' if r['default'] else ''}", _recall(m),
                         f"{c['chance_median']:g} ({c['p_one_sided']})" if c else "-"] + [_recall(m, t) for t in types]
                        + [_f(m["false_per_10min"]), m["false_by_kind"]])
        lines.append(_table(head, body))
    if vids:
        lines += ["", "## diagnostics per video"]
        for v in vids:
            d = v["diag"]
            e = d["eye"]
            lines.append(f"{v['name']}: phone {d['phone']}; presence {d['presence']}")
            lines.append(f"  eye baseline {e.get('baseline')}; eye_h {e.get('eye_h')}; eye_v {e.get('eye_v')}; "
                         f"yaw {e.get('yaw')}; pitch {e.get('pitch')}")
        lines += ["", "## still-face drift (per 30 s window, the static rule's measure; the rule calls < 0.05 static)"]
        for g, p in out["pooled"].items():
            lines.append(f"{g}: {p['drift']}")
        lines += ["", "## CPU"]
        for g, p in out["pooled"].items():
            lines.append(f"{g}: {p['cpu']}")
    return "\n".join(lines)
