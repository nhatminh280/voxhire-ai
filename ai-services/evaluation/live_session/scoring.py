"""Score each scenario of a live session against its expected outcome.

A scenario's window runs from its ``scn_start`` to its ``scn_end`` in the bot timeline (S10 starts at its
first spoken fragment: the Q&A answers before it belong to the setup). Inside the window the scorer
counts log lines, reads the checkpoint rows and compares the transcript with the clip's source text by word
recall (the words themselves are never written out). Every check is a name and a boolean; a scenario
passes when all its checks hold. The three checks every scenario shares: no lost turn, no double reply,
no ERROR/Traceback in the window.

Proctoring is silent: S2-S4 post ``gaze_away`` and check that the worker said nothing, muted nothing, cut
nothing and still delivered and answered the turn. Session A also gets one check on its last scenario: after
three posted signals the session was not ended (see ``session_not_ended_by_proctoring``).
"""
from __future__ import annotations

from dataclasses import dataclass, field

from . import clips
from . import metrics as M
from .scenarios import BY_ID, Scenario

RECALL_OK = 0.6  # share of a clip's words the transcript must hold (STT is not perfect)
SHORT_RECALL_OK = 0.5  # for 1-3 word clips ("Qdrant là gì ạ?", "Dạ có ạ")
END_STATES = ("evaluating", "completed", "awaiting_hr", "awaiting_review")
# Every state the session is over in; mirrors ``app/orchestrator/actions.END_STATES``. ``END_STATES`` above stays
# the normal-completion set (S10's ``session_ended``): a failed or canceled session is not a normal end there.
OVER_STATES = END_STATES + ("failed", "canceled")
TAIL_S = 0.0  # the next scenario starts at the same instant: no tail


@dataclass
class Result:
    id: str
    title: str
    checks: dict[str, bool] = field(default_factory=dict)
    facts: dict = field(default_factory=dict)
    ruling: str = ""  # a documented adaptation (set by the runner)

    @property
    def passed(self) -> bool:
        return bool(self.checks) and all(self.checks.values())

    @property
    def failed_checks(self) -> list[str]:
        return [k for k, v in self.checks.items() if not v]


def windows(timeline: list[dict]) -> dict[str, tuple[float, float]]:
    """Scenario id -> (start, end) epoch seconds from the bot timeline; S10 starts at its first fragment."""
    out: dict[str, list[float]] = {}
    for rec in timeline:
        if rec["ev"] == "scn_start":
            out[rec["scn"]] = [M.tl_ts(rec), float("inf")]
        elif rec["ev"] == "scn_end" and rec["scn"] in out:
            out[rec["scn"]][1] = M.tl_ts(rec) + TAIL_S
    if "S10" in out:
        first = next((M.tl_ts(r) for r in timeline if r["ev"] == "clip_start" and r.get("clip") == "s10a"), None)
        if first is not None:
            out["S10"][0] = first - 0.5
    return {k: (v[0], v[1]) for k, v in out.items() if v[1] != float("inf")}


def timeline_facts(timeline: list[dict], scn: str) -> dict:
    return {r["key"]: r["value"] for r in timeline if r["ev"] == "fact" and r.get("scn") == scn}


def _count(events: list[M.Event], key: str, svc: str = "worker") -> int:
    return len(M._grab(events, key, svc))


def agent_utterances(timeline: list[dict], after: float, gap_s: float = 1.5) -> int:
    """Agent speech after ``after`` (epoch), bursts closer than ``gap_s`` counted as one utterance."""
    starts = sorted(M.tl_ts(r) for r in timeline if r["ev"] == "agent_speech_start" and M.tl_ts(r) >= after)
    ends = sorted(M.tl_ts(r) for r in timeline if r["ev"] == "agent_speech_end")
    n, last_end = 0, None
    for t in starts:
        if last_end is None or t - last_end > gap_s:
            n += 1
        last_end = next((e for e in ends if e >= t), t)
    return n


def proctor_mic_locks(timeline: list[dict]) -> int:
    """``control:mic`` packets the bot received for a proctoring reason (a reminder's mute / restore)."""
    return sum(1 for r in timeline if r["ev"] == "mic_control" and str(r.get("reason") or "").startswith("proctoring"))


def session_not_ended_by_proctoring(ev: M.Evidence) -> bool:
    """True when at least three gaze_away posts were accepted and the session was still running afterwards:
    no worker ``ending interview`` line, the checkpoint neither failed nor in an end state. No checkpoint: False."""
    posts = sum(1 for r in ev.timeline if r["ev"] == "proctor_post_done" and r.get("status") == 200)
    cp = ev.checkpoint
    if cp is None or posts < 3:
        return False
    return (_count(ev.events, "ending") == 0 and M.ended_by_error(cp) is False
            and cp.get("state") not in OVER_STATES)


def _candidate_text(history: list[dict]) -> str:
    return " ".join(h.get("content") or "" for h in history if h.get("role") == "candidate")


def _recalls(s: Scenario, text: str) -> dict[str, float]:
    return {c: round(M.word_recall(clips.TEXTS[c], text), 2) for c in s.clips}


def score_scenario(s: Scenario, ev: M.Evidence, window: tuple[float, float]) -> Result:
    """The result of one scenario; ``ev`` is the whole session's evidence."""
    w = ev.window(*window)
    cp = w.checkpoint
    events = w.events
    res = Result(s.id, s.title)
    tf = timeline_facts(ev.timeline, s.id)
    text = _candidate_text(w.history)
    recalls = _recalls(s, text)
    cand_turns = [t for t in (cp or {}).get("turns", []) if t.get("role") == "candidate"]
    replies = M._agent_replies(cp) if cp else []
    main_rows = [q for q in (cp or {}).get("question_log", []) if q.get("main_index") is not None]
    nudges = [q for q in (cp or {}).get("question_log", []) if q.get("move") == "nudge"]
    sent, answered = _count(events, "sent"), _count(events, "answered")
    cuts, halluc = _count(events, "cut"), _count(events, "halluc_stt") + _count(events, "halluc_turn")
    # regression sentinels: the removed reminder code's log lines, and the mic lock packets the bot would see
    reminders = _count(events, "reminder")
    mic_locks = proctor_mic_locks(w.timeline)
    signals = _count(events, "violation")
    thanks = _count(events, "thanks", "orchestrator")  # the closing line, as the orchestrator sent it
    last_clip_end = max((t1 for t0, t1, n in M.speech_clips(w.timeline) if n == "s10end"), default=None)
    res.facts = {"candidate_turns": len(cand_turns), "replies": replies, "sent": sent, "answered": answered,
                 "cut_offs": cuts, "hallucinations": halluc, "reminders_spoken": reminders,
                 "mic_locks": mic_locks, "signals_received": signals,
                 "main_moves": len(main_rows), "nudges": len(nudges), "recall": recalls,
                 "turns_merged": _count(events, "held") + _count(events, "merged_after"), **tf}
    lat = M.reply_start_latencies(w.timeline)
    if lat:
        res.facts["reply_start_s"] = round(lat[-1], 2)

    c = res.checks
    have_cp = cp is not None
    c["no_lost_turn"] = M.lost_turns(events, w.timeline)["count"] == 0
    c["no_double_reply"] = (M.double_replies(cp) == 0) if have_cp else False
    c["no_log_error"] = M.log_errors(events) == 0

    def recall_ok(*names: str, floor: float = RECALL_OK) -> bool:
        return all(recalls.get(n, 0.0) >= floor for n in names)

    if s.id == "S1":
        c["in_transcript"] = len(cand_turns) == 1 and recall_ok("long")
        c["one_turn_one_reply"] = sent == 1 and answered == 1 and replies == [1]
        c["no_reminder_no_cut"] = reminders == 0 and cuts == 0
    elif s.id in ("S2", "S3"):
        c["signal_received"] = signals >= 1  # else the check below proves nothing
        c["no_reminder_spoken"] = reminders == 0 and mic_locks == 0
        c["no_cut"] = cuts == 0
        c["held_in_transcript"] = len(cand_turns) == 1 and recall_ok("long")
        c["one_turn_one_reply"] = sent == 1 and replies == [1]
    elif s.id == "S4":
        c["signal_received"] = signals >= 1
        c["no_reminder_spoken"] = reminders == 0 and mic_locks == 0
        c["no_cut"] = cuts == 0
        c["both_halves_in_transcript"] = recall_ok("s4a", "s4b", floor=SHORT_RECALL_OK)
        c["answered_once"] = bool(replies) and replies[-1] == 1
    elif s.id == "S5":
        c["question_in_transcript"] = len(cand_turns) >= 1 and recall_ok("s5", floor=SHORT_RECALL_OK)
        c["no_main_move"] = len(main_rows) == 0
        c["answered_once"] = replies == [1]
    elif s.id == "S6":
        c["agent_spoke_unprompted"] = tf.get("agent_spoke_unprompted") is True
        c["silence_nudge"] = len(nudges) >= 1
        c["no_main_move"] = len(main_rows) == 0
        c["no_candidate_turn"] = len(cand_turns) == 0
    elif s.id == "S7":
        c["noise_while_agent_speaking"] = (tf.get("noise_knock_while_agent_speaking") is True
                                           and tf.get("noise_burst_while_agent_speaking") is True)
        c["agent_not_cut"] = cuts == 0
        c["no_made_up_turn"] = len(cand_turns) == 1 and recall_ok("long")
    elif s.id == "S8":
        c["short_answer_in_transcript"] = len(cand_turns) == 1 and recall_ok("s8", floor=0.66)
        c["not_dropped"] = halluc == 0
        c["answered_once"] = replies == [1]
    elif s.id == "S9":
        c["agent_had_started"] = tf.get("agent_started") is True
        c["agent_stopped"] = cuts >= 1
        c["whole_sentence_in_one_turn"] = len(cand_turns) == 1 and recall_ok("s9a", "s9b", floor=SHORT_RECALL_OK)
        c["answered_once"] = bool(replies) and replies[-1] == 1
    elif s.id == "S10":
        final = tf.get("final_state")
        c["both_fragments_in_transcript"] = recall_ok("s10a", "s10b", floor=SHORT_RECALL_OK)
        c["answered_once"] = sum(replies[:-1]) == 1 if replies else False
        c["thanks_once"] = thanks == 1
        if tf.get("thanks_wait") is True and last_clip_end is not None:  # the bot stayed to hear it
            c["thanks_heard_once"] = agent_utterances(w.timeline, last_clip_end) == 1
        c["session_ended"] = final in END_STATES
        c["not_ended_by_error"] = M.ended_by_error(cp) is False if have_cp else False
    return res


def score_session(scenario_ids: list[str], ev: M.Evidence) -> list[Result]:
    """Score the scenarios of one session; a scenario the bot never reached fails with ``not_run``."""
    wins = windows(ev.timeline)
    out = []
    for sid in scenario_ids:
        s = BY_ID[sid]
        if sid not in wins:
            r = Result(sid, s.title)
            r.checks["not_run"] = False
            out.append(r)
        else:
            out.append(score_scenario(s, ev, wins[sid]))
    if {"S2", "S3", "S4"} <= set(scenario_ids) and out and "not_run" not in out[-1].checks:
        # the three signals have been posted by the end of the last scenario; the session must still be running
        out[-1].checks["session_not_ended_by_proctoring"] = session_not_ended_by_proctoring(ev)
    return out
