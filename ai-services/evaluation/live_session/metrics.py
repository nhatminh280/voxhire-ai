"""Metrics of one live interview session, from its logs, transcript and orchestrator checkpoint.

Inputs (all optional except the logs):
  * ``docker compose logs -t interview-agent orchestrator`` text (the worker logs JSON lines, the
    orchestrator logs ``LEVEL:logger:message`` lines);
  * ``conversation_history`` of the interview (list of ``{ts, role, content}``, from the DB);
  * the bot's timeline (``timeline_<tag>.jsonl`` records ``{t, ev, ...}``);
  * the orchestrator checkpoint numbers (``checkpoint_dump.py``: question log without text, turn sizes);
  * the OpenRouter spend of the session (``cost.py``).

Output: a JSON-able dict and a Markdown table. Only numbers, codes and (in the per-scenario notes of the
runner) at most the first 8 words of a line are printed. The candidate's words are read (the leak check
needs them) but never written out.

UNACCEPTABLE errors (the release gate needs every one of them to be 0)
  lost_turns       Clusters (15 s apart at most) of: (a) a ``vad segment`` of >= 1.0 s that no ``stt final``
                   followed within 25 s; (b) an ``stt final`` that no ``candidate turn sent`` / ``held for
                   merging`` followed within 25 s and that was not dropped as a hallucination;
                   (c) retired: the worker no longer commits a turn for a proctoring reminder;
                   (d) with the bot timeline: a speech clip (mic not muted at its first frame) that no ``vad
                   segment`` ended within 12 s after it, i.e. speech the worker never saw as a segment (a
                   turn cleared in flight would do this: no log line says so, the bot does).
                   (e) an ``stt final`` that the delivered turns do not hold: each ``candidate turn sent`` /
                   ``held for merging`` / ``dropped a hallucinated turn`` line (K chars) takes the run of not-yet
                   taken finals (logged up to it) whose chars add up to K within max(8, 20 %): the earliest start,
                   then the longest run (a fix shrinks a turn, so the chars are only near). Older
                   finals before that run are stepped over and lost; with no run that close there is no
                   judgement and the whole pool is taken. A final no line takes is lost. This is the live-run-g2
                   pattern: LiveKit committed seg 1 alone and seg 2's FINAL stayed behind, while some delivery
                   within 25 s hid it from (b). A counts-only heuristic (it never reads the words).
                   (f) a worker ``candidate text not delivered: N segments, M chars`` warning (the worker's
                   own report that yielded FINALs expired undelivered).
                   One cluster = one lost turn.
  double_replies   Per candidate turn of the checkpoint transcript: the agent turns that follow it before the
                   next candidate turn, minus 1, counted only for answer replies (not silence nudges, not
                   the closing thanks). None when there is no checkpoint.
  wrong_move_ons   A move to a new main question with no content behind it. After an answer it is wrong when
                   the candidate said fewer than THIN_ANSWER_WORDS (12) words since the previous main
                   question and the move is not the sanctioned ``no_answer`` / ``admits_unknown``. After
                   silence it is wrong when no nudge came since the previous main question. KL: an
                   ``encourage_unknown`` line since the previous main question counts as the one extra chance
                   already given: a short real attempt after it is a normal answer, so the move-on is never
                   wrong; for the silence rule it is a nudge unless a ``reask`` (rejoin / mic back) came after
                   it (the silence ladder then restarts). None when there
                   is no checkpoint (reported as "not measured").
  ended_by_error   The checkpoint says ``failed`` or end reason ``agent_failed``. None without checkpoint.
  log_errors       Worker or orchestrator lines at ERROR/CRITICAL level plus lines holding a Traceback. The worker's
                   ``proctoring checkpoints push failed: N`` line is a WARNING (it is what a missing backend B14 route
                   logs), so it never counts here; it is counted on its own (``checkpoints_push_failed``).
  leaked_chars     Letters of the candidate's words found in the logs: every word 3-gram of a candidate turn
                   (casefolded, punctuation stripped) is searched in the normalised log lines; the letters
                   of the words covered by a matching 3-gram are counted once each. With the ASR fix on, the
                   checkpoint's ``asr_log`` also holds what the STT heard (``segments[].raw``); each raw text is
                   tested by the same rule (the fixer may log a raw word the fixed text no longer has). No
                   ``asr_log`` (old evidence, flag off) -> exactly the old number.

COMPARISON metrics
  reply latency    ``answered_in_s``: the worker's ``candidate turn answered in X s`` (p50/p95). With the bot
                   timeline also ``reply_start_s``: end of a candidate utterance (last frame of a
                   speech clip not followed by another clip within 3 s) to the next agent speech start.
  cut_offs / reply_held / replays   ``reply cut off`` lines; ``reply held`` lines (R4c, one per hold; the refusals
                   ``cut reply not replayed: ...`` are not counted); ``cut reply replayed`` lines.
  hallucinations   ``dropped a hallucinated STT transcript`` and ``... turn`` lines.
  stt              ``stt request`` outcomes (ok, empty, error, cancelled, unfinished = start without outcome)
                   and ms p50/p95 of the finished ones; ``stt empty`` segment lines.
  proctoring       Proctoring is silent. ``signals_received`` = ``proctoring violation`` lines; ``checkpoints_pushed`` /
                   ``checkpoints_push_failed`` = the sums of N in ``proctoring checkpoints pushed: N`` / ``push failed: N``.
                   ``reminders_spoken`` is a regression sentinel (must be 0): the removed
                   ``proctoring reminder speaking`` line (the bot's timeline also sees any proctoring mic lock).
  safe_path        ``safe path`` warnings of the orchestrator.
  asr fix          ``asr fix: N replaced, M suspect, llm X, T ms total`` and ``asr fix: failed, T ms total``
                   (worker; not the guard's ``asr fix: vi word list missing``): T ms p50/p95, layer-3 outcomes
                   (ok / timeout / error; ``failed`` = the fix itself failed), replacements summed. ``asr fix
                   turn: N segments, last T ms`` lines are only counted. A turn delivered from the whole-turn STT
                   logs ``asr fix turn: whole, N replaced, llm X, T ms`` (its fix ran inside the whole-turn run) and
                   no ``asr fix:`` line: it counts as a turn line and as ``whole_lines``, its N as ``whole_replaced``
                   (not in ``replaced``, which stays per segment).
  report stt       The worker's report STT lines (AssemblyAI, after the session; voice/report_stt.py): ``report stt: ok
                   T ms, K KB`` (count, T p50/p95, K summed), ``failed (<code>)`` and ``skipped (<reason>)`` (counts per
                   code / reason), ``revision rejected`` / ``revision not sent``, and the leave's ``drain D/N`` (D of
                   the N still running finished in the bound, summed). AssemblyAI's copy (app/infra/stt/assemblyai.py):
                   ``cleanup (<outcome>)`` per transcript handed to a cleanup (deleted / gone / failed / gave_up),
                   ``undeletable (no_id)`` (a create cut short: an id never learnt), ``pending delete saved N`` / ``not
                   saved N (<why>)`` (ids left at the close, summed) and a session's ``sweep D/N`` (D of the N ids an
                   earlier worker left deleted, summed). Absent from results saved before it.
"""
from __future__ import annotations

import datetime as dt
import json
import math
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Iterable

THIN_ANSWER_WORDS = 12  # app/agents/interview_core/policy.py THIN_ANSWER_WORDS
SANCTIONED_MOVES = frozenset({"no_answer", "admits_unknown"})
VAD_MIN_S = 1.0  # shorter segments (a click, a cough) are noise, not a turn
MATCH_S = 25.0  # a final / a delivery must follow a segment / a final this soon
CLUSTER_S = 15.0
THANKS_PREFIX = "Cảm ơn bạn đã tham gia"  # fsm.THANKS: the closing line


@dataclass(frozen=True)
class Event:
    """One parsed log line."""

    ts: float
    svc: str  # "worker" | "orchestrator"
    level: str
    msg: str
    raw: str = ""


_LINE = re.compile(r"^(?P<svc>\S+)\s+\|\s+(?P<ts>\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?)Z\s+(?P<rest>.*)$")
_ORCH_LEVEL = re.compile(r"^(DEBUG|INFO|WARNING|ERROR|CRITICAL):")


def iso_to_epoch(text: str) -> float:
    """'2026-11-09T20:50:28.053905123Z' (any fraction length) -> epoch seconds."""
    text = text.rstrip("Z")
    base, _, frac = text.partition(".")
    value = dt.datetime.strptime(base, "%Y-%m-%dT%H:%M:%S").replace(tzinfo=dt.timezone.utc)
    return value.timestamp() + (float("0." + frac) if frac else 0.0)


def parse_logs(text: str) -> list[Event]:
    """Parse ``docker compose logs -t`` text; lines of other services and unparsable lines are skipped."""
    events: list[Event] = []
    for line in text.splitlines():
        m = _LINE.match(line)
        if not m:
            continue
        svc_name, rest = m.group("svc"), m.group("rest")
        ts = iso_to_epoch(m.group("ts"))
        if "interview-agent" in svc_name:
            try:
                j = json.loads(rest)
            except ValueError:
                events.append(Event(ts, "worker", "INFO", rest, rest))  # a non-JSON line (library output)
                continue
            events.append(Event(ts, "worker", str(j.get("level", "INFO")).upper(), str(j.get("message", "")),
                                _flatten(j)))
        elif "orchestrator" in svc_name:
            lm = _ORCH_LEVEL.match(rest)
            events.append(Event(ts, "orchestrator", lm.group(1) if lm else "INFO", rest, rest))
    return events


def _flatten(obj: Any) -> str:
    """All string values of a JSON object joined: what a leak could hide in."""
    if isinstance(obj, str):
        return obj
    if isinstance(obj, dict):
        return " ".join(_flatten(v) for v in obj.values())
    if isinstance(obj, list):
        return " ".join(_flatten(v) for v in obj)
    return ""


def percentile(values: Iterable[float], q: float) -> float | None:
    """Linear-interpolated percentile (q in 0..100); None for no values."""
    xs = sorted(values)
    if not xs:
        return None
    if len(xs) == 1:
        return xs[0]
    pos = (len(xs) - 1) * q / 100.0
    lo, hi = math.floor(pos), math.ceil(pos)
    return xs[lo] + (xs[hi] - xs[lo]) * (pos - lo)


def _r(value: float | None, nd: int = 2) -> float | None:
    return None if value is None else round(value, nd)


def _words(text: str) -> list[str]:
    """Casefolded words, accents kept, punctuation dropped."""
    text = unicodedata.normalize("NFC", text).casefold()
    return re.findall(r"[^\W_]+", text)


def word_recall(expected: str, got: str) -> float:
    """Share of the expected words found in ``got`` (multiset-free: each expected word once)."""
    want = _words(expected)
    if not want:
        return 1.0
    have = set(_words(got))
    return sum(1 for w in want if w in have) / len(want)


# ---------------------------------------------------------------------------------------------- evidence


@dataclass
class Evidence:
    """Everything known about one session (or a time slice of it)."""

    events: list[Event]
    history: list[dict] = field(default_factory=list)
    timeline: list[dict] = field(default_factory=list)
    checkpoint: dict | None = None
    cost_usd: float | None = None

    def window(self, t0: float, t1: float) -> "Evidence":
        """The slice of the evidence inside [t0, t1] (the checkpoint's rows are sliced by ts too)."""
        cp = self.checkpoint
        if cp is not None:
            cp = dict(cp)
            cp["question_log"] = [q for q in cp.get("question_log", []) if t0 <= (q.get("ts") or 0) <= t1]
            cp["turns"] = [t for t in cp.get("turns", []) if t0 <= (t.get("ts") or 0) <= t1]
            if "asr_log" in cp:
                cp["asr_log"] = [a for a in cp["asr_log"] if t0 <= (a.get("ts") or 0) <= t1]
            cp["_sliced"] = True
        return Evidence(
            events=[e for e in self.events if t0 <= e.ts <= t1],
            history=[h for h in self.history if t0 <= (h.get("ts") or 0) <= t1],
            timeline=[r for r in self.timeline if t0 <= tl_ts(r) <= t1],
            checkpoint=cp,
        )


def tl_ts(rec: dict) -> float:
    return iso_to_epoch(rec["t"])


def load_timeline(text: str) -> list[dict]:
    return [json.loads(line) for line in text.splitlines() if line.strip()]


# ---------------------------------------------------------------------------------------------- log facts

_RX = {
    "vad": re.compile(r"^vad segment: ([\d.]+) s"),
    "final": re.compile(r"^stt final: (\d+) chars"),
    "stt_start": re.compile(r"^stt request: start"),
    "stt_done": re.compile(r"^stt request: (ok|empty|cancelled|error[^ ]*(?: [^ ]+)?) after (\d+) ms"),
    "sent": re.compile(r"^candidate turn sent \((\d+) chars\)"),
    "held": re.compile(r"^candidate turn held for merging(?: \((\d+) chars\))?"),
    "answered": re.compile(r"^candidate turn answered in ([\d.]+) s"),
    "merged_after": re.compile(r"^candidate turn merged after reply started"),
    "cut": re.compile(r"^reply cut off by the candidate"),
    "reply_held": re.compile(r"^reply held: the candidate is speaking again"),
    "replay": re.compile(r"cut reply replayed"),
    "halluc_stt": re.compile(r"^dropped a hallucinated STT transcript"),
    "halluc_turn": re.compile(r"^dropped a hallucinated turn(?: \((\d+) chars\))?"),
    "undelivered": re.compile(r"^candidate text not delivered: (\d+) segments"),
    "stt_empty": re.compile(r"^stt empty: no transcript"),
    "violation": re.compile(r"^proctoring violation:"),
    # silent proctoring: the worker logs one info line per accepted signal and these two per push
    "pushed": re.compile(r"^proctoring checkpoints pushed: (\d+)"),
    "push_failed": re.compile(r"^proctoring checkpoints push failed: (\d+)"),
    # the reminder code is gone; this line means it came back (regression sentinel, must stay 0)
    "reminder": re.compile(r"^proctoring reminder speaking"),
    "ending": re.compile(r"^ending interview "),  # the removed "ending interview X after N proctoring violations"
    "safe": re.compile(r"safe path,"),
    # app/asr_fix/fixer.py FixResult.log_line and app/agents/interview/agent.py; the guard's own "asr fix: vi word
    # list missing, ..." line matches neither alternative
    "asr_fix": re.compile(r"^asr fix: (?:(\d+) replaced, (\d+) suspect, llm (\S+)(?: ms)?, (\d+) ms total"
                          r"|failed, (\d+) ms total)"),
    "asr_turn": re.compile(r"^asr fix turn: (?:(\d+) segments, last (\d+) ms|whole, )"),
    # voice/agent.py _deliver_whole; "whole, T ms" (no replaced count) is the line of the branch's first version
    "asr_whole": re.compile(r"^asr fix turn: whole, (?:(\d+) replaced, llm \S+, )?(\d+) ms"),
    # app/agents/interview/voice/report_stt.py and voice/agent.py
    "report_ok": re.compile(r"^report stt: ok (\d+) ms, (\d+) KB"),
    "report_failed": re.compile(r"^report stt: failed \(([^)]+)\)"),
    "report_skipped": re.compile(r"^report stt: skipped \(([^)]+)\)"),
    "report_rejected": re.compile(r"^report stt: revision rejected"),
    "report_not_sent": re.compile(r"^report stt: revision not sent"),
    "report_drain": re.compile(r"^report stt: drain (\d+)/(\d+)"),
    # app/infra/stt/assemblyai.py (cleanup, no id) and voice/report_stt.py (pending-delete file, sweep)
    "report_cleanup": re.compile(r"^report stt: cleanup \(([^)]+)\)"),
    "report_undeletable": re.compile(r"^report stt: undeletable \(([^)]+)\)"),
    "report_pending_saved": re.compile(r"^report stt: pending delete saved (\d+)"),
    "report_pending_lost": re.compile(r"^report stt: pending delete not saved (\d+)"),
    "report_sweep": re.compile(r"^report stt: sweep (\d+)/(\d+)"),
    "thanks": re.compile(r'"type":\s*"say",\s*"text":\s*"' + THANKS_PREFIX),
}


def _grab(events: list[Event], key: str, svc: str | None = None) -> list[tuple[Event, re.Match]]:
    out = []
    for e in events:
        if svc and e.svc != svc:
            continue
        m = _RX[key].search(e.msg)
        if m:
            out.append((e, m))
    return out


NOISE_CLIPS = ("knock", "burst")
CLIP_VAD_S = 12.0


def speech_clips(timeline: list[dict]) -> list[tuple[float, float, str]]:
    """(start, end, name) of every speech clip the bot sent with the mic open (noise clips and clips that
    began while the mic was muted are left out)."""
    starts: dict[str, float] = {}
    out = []
    for r in sorted(timeline, key=tl_ts):
        if r["ev"] == "clip_first_frame":
            starts[r.get("clip", "")] = -1.0 if r.get("muted") else tl_ts(r)
        elif r["ev"] == "clip_last_frame":
            name = r.get("clip", "")
            t0 = starts.pop(name, None)
            if t0 is not None and t0 > 0 and name not in NOISE_CLIPS:
                out.append((t0, tl_ts(r), name))
    return out


FINAL_PREFIX_TOL = 0.20  # a delivered turn's chars may differ from its finals' sum by this share (fixes, strips)
FINAL_PREFIX_MIN = 8  # ... and by at least this many chars


def finals_missing_from_turns(events: list[Event]) -> list[float]:
    """(e) of ``lost_turns``: the times of the ``stt final`` lines no delivered turn holds (see the docstring).
    Counts only: the finals' and the turns' char counts."""
    finals = [(e.ts, int(m.group(1))) for e, m in _grab(events, "final", "worker")]
    kept = sorted(finals)
    for d in sorted(e.ts for e, _ in _grab(events, "halluc_stt", "worker")):
        # a dropped hallucination is no turn: it takes the latest final logged up to it (just before it)
        hit = next((f for f in reversed(kept) if d - 3.0 <= f[0] <= d + 0.02), None)
        if hit is not None:
            kept.remove(hit)
    deliveries: list[tuple[float, int | None]] = []
    for key in ("sent", "held", "halluc_turn"):
        for e, m in _grab(events, key, "worker"):
            deliveries.append((e.ts, int(m.group(1)) if m.group(1) else None))
    deliveries.sort(key=lambda d: d[0])
    pool: list[tuple[float, int]] = []
    skipped: list[float] = []  # finals a later delivery stepped over: older than the run it holds
    nxt = 0
    for d_ts, k in deliveries:
        while nxt < len(kept) and kept[nxt][0] <= d_ts + 0.2:  # a final is logged just before its delivery
            pool.append(kept[nxt])
            nxt += 1
        if not pool:
            continue
        run: tuple[int, int] | None = None  # (start, end) of the earliest, then longest, run of the pool within K's tolerance
        if k is not None:
            tol = max(FINAL_PREFIX_MIN, FINAL_PREFIX_TOL * k)
            for j in range(len(pool)):
                total = 0
                for i in range(j, len(pool)):
                    total += pool[i][1]
                    if abs(k - total) <= tol:
                        run = (j, i + 1)  # a later i is a longer run from the same start: it wins
                if run is not None:
                    break  # the earliest start with any run in tolerance
        if run is None:  # no chars (an old log line) or no run close enough: no judgement, the whole pool
            pool = []
        else:
            skipped += [ts for ts, _ in pool[:run[0]]]
            pool = pool[run[1]:]
    return skipped + [ts for ts, _ in pool]  # finals after the last delivery are (b)'s: nobody delivered them


def lost_turns(events: list[Event], timeline: list[dict] | None = None) -> dict:
    """The lost-turn clusters (see the module docstring); returns the count and its causes."""
    vads = [(e.ts, float(m.group(1))) for e, m in _grab(events, "vad", "worker")]
    finals = [e.ts for e, _ in _grab(events, "final", "worker")]
    delivered = sorted([e.ts for e, _ in _grab(events, "sent", "worker")]
                       + [e.ts for e, _ in _grab(events, "held", "worker")])
    drops = sorted(e.ts for e, _ in _grab(events, "halluc_stt", "worker") + _grab(events, "halluc_turn", "worker"))
    causes: list[tuple[float, str]] = []

    used: set[int] = set()  # (a) a vad segment with no final after it
    for t, dur in vads:
        if dur < VAD_MIN_S:
            continue
        hit = next((i for i, f in enumerate(finals) if i not in used and t - 0.5 <= f <= t + MATCH_S), None)
        if hit is None:
            causes.append((t, "vad_without_final"))
        else:
            used.add(hit)

    for f in finals:  # (b) a final nobody delivered (a hallucination drop is a delivery of a kind)
        if any(f - 0.5 <= d <= f + MATCH_S for d in delivered):
            continue
        if any(f - 0.5 <= d <= f + MATCH_S for d in drops):
            continue
        causes.append((f, "final_not_delivered"))

    for ts in finals_missing_from_turns(events):  # (e) a final the delivered turns do not hold
        causes.append((ts, "final_missing_from_turn"))

    for e, _ in _grab(events, "undelivered", "worker"):  # (f) the worker's own lost-text warning
        causes.append((e.ts, "text_not_delivered"))

    for t0, t1, _name in speech_clips(timeline or []):  # (d) speech that never became a vad segment
        if not any(t0 <= t <= t1 + CLIP_VAD_S for t, _ in vads):
            causes.append((t1, "clip_without_vad"))

    causes.sort()
    clusters, last = 0, None
    for t, _ in causes:
        if last is None or t - last > CLUSTER_S:
            clusters += 1
        last = t
    return {"count": clusters, "causes": sorted({c for _, c in causes})}


def log_errors(events: list[Event]) -> int:
    n = 0
    for e in events:
        if e.level in ("ERROR", "CRITICAL") or "Traceback (most recent call last)" in e.raw:
            n += 1
    return n


def proctor_push_counts(events: list[Event]) -> tuple[int, int]:
    """(checkpoints pushed, checkpoints whose push failed): sums of N in the worker's two push lines.
    A batch that failed and was pushed again later is counted in both."""
    return (sum(int(m.group(1)) for _, m in _grab(events, "pushed", "worker")),
            sum(int(m.group(1)) for _, m in _grab(events, "push_failed", "worker")))


def stt_stats(events: list[Event]) -> dict:
    starts = len(_grab(events, "stt_start", "worker"))
    counts = {"ok": 0, "empty": 0, "error": 0, "cancelled": 0}
    ms: list[float] = []
    for _, m in _grab(events, "stt_done", "worker"):
        kind = "error" if m.group(1).startswith("error") else m.group(1)
        counts[kind] += 1
        ms.append(float(m.group(2)))
    done = sum(counts.values())
    return {**counts, "started": starts, "unfinished": max(0, starts - done),
            "ms_p50": _r(percentile(ms, 50), 0), "ms_p95": _r(percentile(ms, 95), 0),
            "empty_segments": len(_grab(events, "stt_empty", "worker")), "_ms": ms}


def asr_fix_stats(events: list[Event]) -> dict:
    """Counts and times of the worker's ``asr fix:`` lines (see the module docstring); no text."""
    counts = {"llm_ok": 0, "llm_timeout": 0, "llm_error": 0, "failed": 0, "replaced": 0}
    ms: list[float] = []
    lines = 0
    for _, m in _grab(events, "asr_fix", "worker"):
        lines += 1
        if m.group(5) is not None:
            counts["failed"] += 1
            ms.append(float(m.group(5)))
            continue
        counts["replaced"] += int(m.group(1))
        ms.append(float(m.group(4)))
        llm = m.group(3)
        if llm.isdigit():  # "llm 420 ms": the call finished
            counts["llm_ok"] += 1
        elif llm in ("timeout", "error"):
            counts["llm_" + llm] += 1
    whole = _grab(events, "asr_whole", "worker")
    return {**counts, "fix_lines": lines, "turn_lines": len(_grab(events, "asr_turn", "worker")),
            "whole_lines": len(whole), "whole_replaced": sum(int(m.group(1) or 0) for _, m in whole),
            "fix_ms_p50": _r(percentile(ms, 50), 0), "fix_ms_p95": _r(percentile(ms, 95), 0), "_ms": ms}


def report_stt_stats(events: list[Event]) -> dict:
    """Counts and times of the worker's ``report stt:`` lines (see the module docstring); no text."""
    def per(key: str) -> dict[str, int]:
        out: dict[str, int] = {}
        for _, m in _grab(events, key, "worker"):
            out[m.group(1)] = out.get(m.group(1), 0) + 1
        return out

    def total(key: str, group: int = 1) -> int:
        return sum(int(m.group(group)) for _, m in _grab(events, key, "worker"))

    ok = _grab(events, "report_ok", "worker")
    ms = [float(m.group(1)) for _, m in ok]
    return {"ok": len(ok), "failed": per("report_failed"), "skipped": per("report_skipped"),
            "rejected": len(_grab(events, "report_rejected", "worker")),
            "not_sent": len(_grab(events, "report_not_sent", "worker")),
            "drained": total("report_drain"), "drain_total": total("report_drain", 2),
            "kb_total": sum(int(m.group(2)) for _, m in ok),
            "cleanup": per("report_cleanup"), "undeletable": per("report_undeletable"),
            "pending_saved": total("report_pending_saved"), "pending_lost": total("report_pending_lost"),
            "swept": total("report_sweep"), "sweep_total": total("report_sweep", 2),
            "ms_p50": _r(percentile(ms, 50), 0), "ms_p95": _r(percentile(ms, 95), 0), "_ms": ms}


_REPORT_COUNTS = ("ok", "rejected", "not_sent", "drained", "drain_total", "kb_total", "pending_saved", "pending_lost",
                  "swept", "sweep_total")
_REPORT_PER_CODE = ("failed", "skipped", "cleanup", "undeletable")


# ---------------------------------------------------------------------------------------------- latency


def reply_start_latencies(timeline: list[dict]) -> list[float]:
    """Seconds from the end of each candidate utterance to the next agent speech start (see docstring)."""
    recs = sorted(((tl_ts(r), r) for r in timeline), key=lambda x: x[0])
    ends: list[float] = []
    for i, (t, r) in enumerate(recs):
        if r["ev"] != "clip_last_frame" or r.get("clip") in ("knock", "burst"):
            continue
        nxt = next((t2 for t2, r2 in recs[i + 1:] if r2["ev"] == "clip_first_frame"), None)
        if nxt is None or nxt - t > 3.0:
            ends.append(t)
    starts = [t for t, r in recs if r["ev"] == "agent_speech_start"]
    out = []
    for i, t in enumerate(ends):
        limit = ends[i + 1] if i + 1 < len(ends) else t + 90
        nxt = next((s for s in starts if t <= s <= limit), None)
        if nxt is not None:
            out.append(nxt - t)
    return out


# ---------------------------------------------------------------------------------------------- leak

_NORM_NONWORD = re.compile(r"[\W_]+")


def _norm_line(text: str) -> str:
    return " " + " ".join(_words(text)) + " "


def asr_raw_texts(cp: dict | None) -> list[str]:
    """What the STT heard, from the checkpoint's ``asr_log`` (empty without one: old evidence, flag off)."""
    if not cp:
        return []
    return [str(seg.get("raw") or "") for entry in cp.get("asr_log") or [] for seg in entry.get("segments") or []]


def leaked_chars(history: list[dict], events: list[Event], raw_texts: Iterable[str] = ()) -> int:
    """Letters of candidate words that appear in the logs (3-gram test, see the module docstring).

    ``raw_texts`` are the STT's raw segments (``asr_raw_texts``): each is tested like a candidate turn."""
    haystack = "".join(_norm_line(e.raw or e.msg) for e in events)
    total = 0
    texts = [t.get("content") or "" for t in history if t.get("role") == "candidate"] + list(raw_texts)
    for text in texts:
        words = _words(text)
        covered: set[int] = set()
        for i in range(len(words) - 2):
            if " " + " ".join(words[i:i + 3]) + " " in haystack:
                covered.update((i, i + 1, i + 2))
        total += sum(len(words[i]) for i in covered)
    return total


# ---------------------------------------------------------------------------------------------- checkpoint


def _agent_replies(cp: dict) -> list[int]:
    """For each candidate turn the number of answer replies after it (silence nudges and the thanks skipped)."""
    turns = cp.get("turns", [])
    silence_idx = {q.get("turn_index") for q in cp.get("question_log", [])
                   if str(q.get("trigger", "")).endswith("silence")}
    out = []
    for i, t in enumerate(turns):
        if t.get("role") != "candidate":
            continue
        n, j = 0, i + 1
        while j < len(turns) and turns[j].get("role") == "agent":
            if not turns[j].get("thanks") and not _is_silence(turns[j], silence_idx, j, cp):
                n += 1
            j += 1
        out.append(n)
    return out


def _is_silence(turn: dict, silence_idx: set, j: int, cp: dict) -> bool:
    if cp.get("_sliced"):  # indices no longer line up after slicing: match the row by timestamp
        return any(str(q.get("trigger", "")).endswith("silence") and abs((q.get("ts") or 0) - (turn.get("ts") or 0)) < 0.01
                   for q in cp.get("question_log", []))
    return j in silence_idx


def double_replies(cp: dict | None) -> int | None:
    if cp is None:
        return None
    return sum(max(0, n - 1) for n in _agent_replies(cp))


def wrong_move_ons(cp: dict | None) -> int | None:
    """Moves to a new main question that had no content behind them (see the module docstring)."""
    if cp is None:
        return None
    rows = sorted((q for q in cp.get("question_log", []) if q.get("phase") == "qa"), key=lambda q: q.get("ts") or 0)
    cand = [t for t in cp.get("turns", []) if t.get("role") == "candidate"]
    prev_main_ts, wrong = None, 0
    for r in rows:
        if r.get("main_index") is None:
            continue
        if prev_main_ts is not None:
            lo, hi = prev_main_ts, r.get("ts") or 0
            if str(r.get("trigger", "")).endswith("silence"):
                nudged = any(q.get("move") == "nudge" and lo < (q.get("ts") or 0) < hi for q in rows)
                # KL: an encouragement is the nudge only while no re-ask (rejoin / mic back) came after it
                nudged = nudged or any(
                    q.get("move") == "encourage_unknown" and lo < (q.get("ts") or 0) < hi
                    and not any(x.get("move") == "reask" and (q.get("ts") or 0) < (x.get("ts") or 0) < hi
                                for x in rows)
                    for q in rows)
                wrong += 0 if nudged else 1
            else:
                words = sum(t.get("words", 0) for t in cand if lo < (t.get("ts") or 0) <= hi)
                encouraged = any(q.get("move") == "encourage_unknown" and lo < (q.get("ts") or 0) < hi for q in rows)
                if words < THIN_ANSWER_WORDS and r.get("move") not in SANCTIONED_MOVES and not encouraged:
                    wrong += 1
        prev_main_ts = r.get("ts") or 0
    return wrong


def ended_by_error(cp: dict | None) -> bool | None:
    if cp is None:
        return None
    return cp.get("state") == "failed" or cp.get("end_reason") == "agent_failed"


# ---------------------------------------------------------------------------------------------- compute

_UNACCEPTABLE = ("lost_turns", "double_replies", "wrong_move_ons", "ended_by_error", "log_errors", "leaked_chars")


def compute(ev: Evidence) -> dict:
    """All metrics of one session as a dict (see the module docstring for the definitions)."""
    events = ev.events
    lost = lost_turns(events, ev.timeline)
    unacceptable = {
        "lost_turns": lost["count"],
        "double_replies": double_replies(ev.checkpoint),
        "wrong_move_ons": wrong_move_ons(ev.checkpoint),
        "ended_by_error": ended_by_error(ev.checkpoint),
        "log_errors": log_errors(events),
        "leaked_chars": leaked_chars(ev.history, events, asr_raw_texts(ev.checkpoint)),
    }
    total = sum(int(v) for v in unacceptable.values() if v is not None)
    answered = [float(m.group(1)) for _, m in _grab(events, "answered", "worker")]
    reply_start = reply_start_latencies(ev.timeline)
    asr = asr_fix_stats(events)
    asr_ms = asr.pop("_ms")
    report = report_stt_stats(events)
    report_ms = report.pop("_ms")
    compare = {
        "answered_in_s": {"n": len(answered), "p50": _r(percentile(answered, 50)), "p95": _r(percentile(answered, 95))},
        "reply_start_s": {"n": len(reply_start), "p50": _r(percentile(reply_start, 50)),
                          "p95": _r(percentile(reply_start, 95))},
        "cut_offs": len(_grab(events, "cut", "worker")),
        "reply_held": len(_grab(events, "reply_held", "worker")),
        "replays": len(_grab(events, "replay", "worker")),
        "hallucinations_dropped": len(_grab(events, "halluc_stt", "worker")) + len(_grab(events, "halluc_turn", "worker")),
        "stt": stt_stats(events),
        "asr": asr,
        "report_stt": report,
        "signals_received": len(_grab(events, "violation", "worker")),
        "reminders_spoken": len(_grab(events, "reminder", "worker")),  # sentinel: must be 0
        "checkpoints_pushed": proctor_push_counts(events)[0],
        "checkpoints_push_failed": proctor_push_counts(events)[1],
        "safe_path": len(_grab(events, "safe", "orchestrator")),
        "turns_sent": len(_grab(events, "sent", "worker")),
        "turns_merged": len(_grab(events, "held", "worker")) + len(_grab(events, "merged_after", "worker")),
        "cost_usd": ev.cost_usd,
    }
    notes = []
    if ev.checkpoint is None:
        notes.append("no checkpoint: double_replies, wrong_move_ons and ended_by_error are not measured")
    if lost["causes"]:
        notes.append("lost-turn causes: " + ", ".join(lost["causes"]))
    stt_ms = compare["stt"].pop("_ms")
    raw = {"answered_in_s": answered, "reply_start_s": reply_start, "stt_ms": stt_ms,  # for pooling runs
           "asr_fix_ms": asr_ms, "report_stt_ms": report_ms}
    return {"unacceptable": unacceptable, "unacceptable_total": total, "compare": compare, "notes": notes,
            "raw": raw}


def combine(parts: list[dict]) -> dict:
    """One run from its sessions' metrics: counts summed, latency percentiles pooled over the raw values."""
    def total(vals: list) -> int | None:
        seen = [v for v in vals if v is not None]
        return sum(int(v) for v in seen) if seen else None

    u = {k: total([p["unacceptable"][k] for p in parts]) for k in _UNACCEPTABLE}
    ended = [p["unacceptable"]["ended_by_error"] for p in parts if p["unacceptable"]["ended_by_error"] is not None]
    u["ended_by_error"] = any(ended) if ended else None
    answered = [x for p in parts for x in p["raw"]["answered_in_s"]]
    reply = [x for p in parts for x in p["raw"]["reply_start_s"]]
    stt_ms = [x for p in parts for x in p["raw"]["stt_ms"]]
    asr_ms = [x for p in parts for x in p["raw"].get("asr_fix_ms", [])]  # results saved before the ASR fix lack it
    report_ms = [x for p in parts for x in p["raw"].get("report_stt_ms", [])]  # ... before the report STT too
    cs = [p["compare"] for p in parts]
    costs = [c["cost_usd"] for c in cs if c["cost_usd"] is not None]
    compare = {
        "answered_in_s": {"n": len(answered), "p50": _r(percentile(answered, 50)), "p95": _r(percentile(answered, 95))},
        "reply_start_s": {"n": len(reply), "p50": _r(percentile(reply, 50)), "p95": _r(percentile(reply, 95))},
        "stt": {k: sum(c["stt"][k] for c in cs) for k in ("ok", "empty", "error", "cancelled", "started", "unfinished",
                                                        "empty_segments")},
        "cost_usd": round(sum(costs), 6) if costs else None,
    }
    compare["stt"].update(ms_p50=_r(percentile(stt_ms, 50), 0), ms_p95=_r(percentile(stt_ms, 95), 0))
    asr_keys = ("llm_ok", "llm_timeout", "llm_error", "failed", "replaced", "fix_lines", "turn_lines", "whole_lines",
                "whole_replaced")
    compare["asr"] = {k: sum(c.get("asr", {}).get(k, 0) for c in cs) for k in asr_keys}
    compare["asr"].update(fix_ms_p50=_r(percentile(asr_ms, 50), 0), fix_ms_p95=_r(percentile(asr_ms, 95), 0))
    reports = [c.get("report_stt", {}) for c in cs]
    compare["report_stt"] = {k: sum(r.get(k, 0) for r in reports) for k in _REPORT_COUNTS}
    for key in _REPORT_PER_CODE:
        merged: dict[str, int] = {}
        for r in reports:
            for code, n in r.get(key, {}).items():
                merged[code] = merged.get(code, 0) + n
        compare["report_stt"][key] = merged
    compare["report_stt"].update(ms_p50=_r(percentile(report_ms, 50), 0), ms_p95=_r(percentile(report_ms, 95), 0))
    for k in ("cut_offs", "reply_held", "replays", "hallucinations_dropped", "signals_received", "reminders_spoken", "checkpoints_pushed",
              "checkpoints_push_failed", "safe_path", "turns_sent", "turns_merged"):
        # results saved before silent proctoring lack the new keys; their "received" count had another name
        compare[k] = sum(c.get(k, c.get("reminders_received", 0) if k == "signals_received" else 0) for c in cs)
    notes = [n for p in parts for n in p.get("notes", [])]
    return {"unacceptable": u, "unacceptable_total": sum(p["unacceptable_total"] for p in parts), "compare": compare,
            "notes": notes, "raw": {"answered_in_s": answered, "reply_start_s": reply, "stt_ms": stt_ms,
                                                        "asr_fix_ms": asr_ms, "report_stt_ms": report_ms}}


def to_markdown(m: dict, title: str = "Session metrics") -> str:
    """The metrics as a Markdown table pair (numbers only)."""
    u, c = m["unacceptable"], m["compare"]

    def cell(v: Any) -> str:
        return "n/m" if v is None else ("yes" if v is True else "no" if v is False else str(v))

    rows = [f"### {title}", "", "| Unacceptable (must be 0) | Value |", "|---|---|"]
    rows += [f"| {k} | {cell(u[k])} |" for k in _UNACCEPTABLE]
    rows += ["", "| Comparison | Value |", "|---|---|"]
    a, r, s = c["answered_in_s"], c["reply_start_s"], c["stt"]
    f = c.get("asr")
    rows += [
        f"| answered_in_s p50 / p95 (n) | {cell(a['p50'])} / {cell(a['p95'])} ({a['n']}) |",
        f"| reply_start_s p50 / p95 (n) | {cell(r['p50'])} / {cell(r['p95'])} ({r['n']}) |",
        f"| cut_offs / reply_held / replays | {c['cut_offs']} / {c.get('reply_held', 0)} / {c['replays']} |",
        f"| hallucinations dropped | {c['hallucinations_dropped']} |",
        f"| stt ok / empty / error / cancelled / unfinished | "
        f"{s['ok']} / {s['empty']} / {s['error']} / {s['cancelled']} / {s['unfinished']} |",
        f"| stt ms p50 / p95 | {cell(s['ms_p50'])} / {cell(s['ms_p95'])} |",
    ]
    if f is not None:
        rows += [
            f"| asr_fix ms p50 / p95 | {cell(f['fix_ms_p50'])} / {cell(f['fix_ms_p95'])} |",
            f"| asr_fix llm ok / timeout / error / failed | "
            f"{f['llm_ok']} / {f['llm_timeout']} / {f['llm_error']} / {f['failed']} |",
            f"| asr replaced | {f['replaced']} |",
            f"| asr fix lines / turn lines (whole) | {f['fix_lines']} / {f['turn_lines']} ({f.get('whole_lines', 0)}) |",
        ]
    report = c.get("report_stt")
    if report is not None:
        rows += [
            f"| report stt ok / failed / skipped / rejected / not sent | {report['ok']} / "
            f"{sum(report['failed'].values())} / {sum(report['skipped'].values())} / {report['rejected']} / "
            f"{report['not_sent']} |",
            f"| report stt ms p50 / p95 | {cell(report['ms_p50'])} / {cell(report['ms_p95'])} |",
            f"| report stt drain done / total | {report['drained']} / {report['drain_total']} |",
        ]
        cleanup = report.get("cleanup", {})  # absent from results saved before the cleanup
        done = cleanup.get("deleted", 0) + cleanup.get("gone", 0)
        rows += [
            f"| report stt AssemblyAI copy: cleanup deleted / not deleted, pending saved / not saved, no id | "
            f"{done} / {sum(cleanup.values()) - done}, {report.get('pending_saved', 0)} / "
            f"{report.get('pending_lost', 0)}, {sum(report.get('undeletable', {}).values())} |",
            f"| report stt sweep deleted / total | {report.get('swept', 0)} / {report.get('sweep_total', 0)} |",
        ]
    rows += [
        f"| proctoring signals received / reminders spoken (must be 0) | "
        f"{c.get('signals_received', c.get('reminders_received', 0))} / {c.get('reminders_spoken', 0)} |",
        f"| proctoring checkpoints pushed / failed | "
        f"{c.get('checkpoints_pushed', 0)} / {c.get('checkpoints_push_failed', 0)} |",
        f"| safe path | {c['safe_path']} |",
        f"| turns sent / merged | {c['turns_sent']} / {c['turns_merged']} |",
        f"| cost USD | {cell(c['cost_usd'])} |",
    ]
    rows += [""] + [f"- {n}" for n in m.get("notes", [])]
    return "\n".join(rows)
