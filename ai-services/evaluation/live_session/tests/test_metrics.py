"""metrics.py on real log lines cut from the G2 live runs (candidate text stripped) and a few synthetic lines.

Real fixtures (tests/fixtures): run10 (two reminders, both turns delivered), run5 (a lost turn: vad segment, no
final, nothing to send), run7 (a harmless nothing-to-send after a natural commit), run8 (STT probe lines).
Formats never seen in those logs (cut off, hallucination drop, safe path, empty/error/cancelled STT) are
written here from the format strings in the worker code and marked SYNTHETIC.
"""
import json
import pathlib

from evaluation.live_session import metrics as M

FX = pathlib.Path(__file__).parent / "fixtures"


def _ev(name):
    return M.parse_logs((FX / name).read_text())


def _synthetic(lines):
    """SYNTHETIC worker/orchestrator lines: (seconds, service, level, message)."""
    out = []
    for sec, svc, level, msg in lines:
        ts = f"2026-11-09T20:50:{sec:06.3f}Z"
        if svc == "worker":
            out.append(f'voxhire-interview-agent | {ts} ' + json.dumps({"message": msg, "level": level}))
        else:
            out.append(f"voxhire-orchestrator | {ts} {level}:app.x:{msg}")
    return M.parse_logs("\n".join(out))


def test_parse_real_logs_has_both_services():
    ev = _ev("run10_two_reminders.log")
    assert {e.svc for e in ev} == {"worker", "orchestrator"}
    assert any(e.msg.startswith("vad segment: 7.77 s") for e in ev)
    assert all(e.ts > 1.7e9 for e in ev)


def test_run10_clean_session_has_no_unacceptable_errors():
    cp = json.loads((FX / "run10_checkpoint.json").read_text())
    hist = [{"ts": 1, "role": "candidate", "content": "một hai ba bốn năm sáu bảy tám"}]
    m = M.compute(M.Evidence(_ev("run10_two_reminders.log"), history=hist, checkpoint=cp))
    u = m["unacceptable"]
    assert u == {"lost_turns": 0, "double_replies": 0, "wrong_move_ons": 0, "ended_by_error": False,
                 "log_errors": 0, "leaked_chars": 0}
    c = m["compare"]
    assert c["turns_sent"] == 2 and c["signals_received"] == 2 and c["reminders_spoken"] == 2  # old log: the sentinel sees the removed line
    assert c["answered_in_s"]["n"] == 2 and c["answered_in_s"]["p50"] == 4.8  # 6.7 and 2.9 s
    assert c["stt"]["ok"] == 2 and c["stt"]["started"] == 2 and c["stt"]["unfinished"] == 0
    assert c["stt"]["ms_p50"] in (816, 817)  # 888 and 745 ms


def test_run10_timeline_gives_reply_start_latency():
    tl = M.load_timeline((FX / "run10_timeline.jsonl").read_text())
    lat = M.reply_start_latencies(tl)
    assert len(lat) == 2 and all(0 < x < 5 for x in lat)  # reminder first (about 2.2 s), then the reply (4.4 s)


def test_run5_lost_turn_is_counted_once():
    ev = _ev("run5_lost_turn.log")
    lost = M.lost_turns(ev)
    assert lost["count"] == 1  # the vad segment without a final (the old nothing-to-send line is no longer read)
    assert "vad_without_final" in lost["causes"]


def test_run8_stt_probe_lines():
    s = M.stt_stats(_ev("run8_stt_probe.log"))
    assert s["ok"] == s["started"] and s["error"] == s["empty"] == s["cancelled"] == 0
    assert 600 <= s["ms_p50"] <= 1000


def test_stt_outcomes_synthetic():
    ev = _synthetic([
        (1, "worker", "INFO", "stt request: start (3.00 s audio)"),
        (2, "worker", "INFO", "stt request: ok after 700 ms (3.00 s audio, 40 chars)"),
        (3, "worker", "INFO", "stt request: start (1.00 s audio)"),
        (4, "worker", "INFO", "stt request: empty after 500 ms (1.00 s audio, 0 chars)"),
        (5, "worker", "INFO", "stt request: start (1.00 s audio)"),
        (6, "worker", "INFO", "stt request: error ReadTimeout after 30000 ms (1.00 s audio, 0 chars)"),
        (7, "worker", "INFO", "stt request: start (1.00 s audio)"),
        (8, "worker", "INFO", "stt request: cancelled after 100 ms (1.00 s audio, 0 chars)"),
        (9, "worker", "INFO", "stt request: start (1.00 s audio)"),  # never finished
        (10, "worker", "INFO", "stt empty: no transcript for a 2.00 s segment"),
    ])
    s = M.stt_stats(ev)
    assert (s["ok"], s["empty"], s["error"], s["cancelled"], s["started"], s["unfinished"]) == (1, 1, 1, 1, 5, 1)
    assert s["ms_p50"] == 600 and s["empty_segments"] == 1


def test_cut_halluc_safe_path_counts_synthetic():
    ev = _synthetic([
        (1, "worker", "INFO", "reply cut off by the candidate 1.2 s after playback began: their next turn may continue the answer"),
        (2, "worker", "INFO", "dropped a hallucinated STT transcript (12 chars)"),
        (3, "worker", "INFO", "dropped a hallucinated turn (12 chars)"),
        (4, "worker", "WARNING", "say cut off by a proctoring reminder: replaying once after it"),  # removed line: ignored
        (5, "worker", "INFO", "cut reply replayed after a dropped or empty turn (1 says)"),
        (6, "orchestrator", "WARNING", "interview abc: safe path, trigger=qa_answer branch=silent final_source=x guard_reasons=[] llm_error_types=[]"),
    ])
    c = M.compute(M.Evidence(ev))["compare"]
    assert c["cut_offs"] == 1 and c["hallucinations_dropped"] == 2 and c["replays"] == 1 and c["safe_path"] == 1


def test_reply_held_lines_counted_next_to_cuts():
    ev = _synthetic([
        (1, "worker", "INFO", "reply held: the candidate is speaking again"),
        (2, "worker", "INFO", "cut reply not replayed: busy"),  # refusals are not counted
        (3, "worker", "INFO", "cut reply not replayed: busy"),
        (4, "worker", "INFO", "cut reply replayed after a dropped or empty turn (1 says)"),
        (5, "worker", "INFO", "reply held: the candidate is speaking again"),
    ])
    m = M.compute(M.Evidence(ev))
    assert m["compare"]["reply_held"] == 2 and m["compare"]["replays"] == 1 and m["compare"]["cut_offs"] == 0
    assert "| cut_offs / reply_held / replays | 0 / 2 / 1 |" in M.to_markdown(m)


def test_error_lines_and_tracebacks_counted():
    ev = _synthetic([
        (1, "orchestrator", "ERROR", "backend end_interview failed twice: interview x stays un-ended"),
        (2, "worker", "ERROR", "boom"),
        (3, "worker", "WARNING", "just a warning"),
        (4, "orchestrator", "INFO", "Traceback (most recent call last):"),
    ])
    assert M.log_errors(ev) == 3


def test_final_without_delivery_is_lost_but_a_drop_is_not():
    lost = _synthetic([
        (1, "worker", "INFO", "vad segment: 3.00 s"),
        (2, "worker", "INFO", "stt final: 50 chars, 0.80 s after end of speech"),
    ])
    assert M.lost_turns(lost) == {"count": 1, "causes": ["final_not_delivered"]}
    dropped = _synthetic([
        (1, "worker", "INFO", "vad segment: 3.00 s"),
        (2, "worker", "INFO", "stt final: 20 chars, 0.80 s after end of speech"),
        (2, "worker", "INFO", "dropped a hallucinated STT transcript (20 chars)"),
    ])
    assert M.lost_turns(dropped)["count"] == 0


def test_short_vad_segment_is_noise_not_a_lost_turn():
    ev = _synthetic([(1, "worker", "INFO", "vad segment: 0.40 s")])
    assert M.lost_turns(ev)["count"] == 0


def test_two_finals_one_turn_is_delivered():
    ev = _synthetic([
        (1, "worker", "INFO", "vad segment: 4.00 s"), (2, "worker", "INFO", "stt final: 60 chars, 0.7 s after end of speech"),
        (4, "worker", "INFO", "vad segment: 4.00 s"), (5, "worker", "INFO", "stt final: 60 chars, 0.7 s after end of speech"),
        (6, "worker", "INFO", "candidate turn sent (121 chars)"),
    ])
    assert M.lost_turns(ev)["count"] == 0


def test_leak_counts_letters_of_matching_trigrams():
    hist = [{"role": "candidate", "content": "Dạ vâng, em từng làm dự án RAG."},
            {"role": "agent", "content": "dạ vâng em từng làm"}]  # the agent's words never count
    leaky = _synthetic([(1, "worker", "DEBUG", "item: dạ vâng em từng")])
    assert M.leaked_chars(hist, leaky) == len("dạ") + len("vâng") + len("em") + len("từng")
    clean = _synthetic([(1, "worker", "INFO", "candidate turn sent (30 chars)")])
    assert M.leaked_chars(hist, clean) == 0


def test_leak_sees_json_escaped_unicode():
    line = 'voxhire-interview-agent | 2026-11-09T20:50:01.000Z {"message": "x", "text": "d\\u1ea1 v\\u00e2ng em t\\u1eebng"}'
    hist = [{"role": "candidate", "content": "dạ vâng em từng"}]
    assert M.leaked_chars(hist, M.parse_logs(line)) > 0


def _cp(rows, turns):
    return {"state": "in_qa", "end_reason": None, "question_log": rows, "turns": turns}


def _row(ts, trigger, move="", main=None, idx=None):
    return {"phase": "qa", "ts": ts, "trigger": trigger, "move": move, "main_index": main, "turn_index": idx}


def _turn(role, ts, words=10, thanks=False):
    return {"role": role, "ts": ts, "words": words, "thanks": thanks}


def test_double_reply_counts_extra_answer_replies_only():
    turns = [_turn("agent", 1), _turn("candidate", 2), _turn("agent", 3), _turn("agent", 4),
             _turn("candidate", 5), _turn("agent", 6), _turn("agent", 7)]
    rows = [_row(3, "qa_answer", "dig", idx=2), _row(4, "qa_answer", "dig", idx=3), _row(7, "qa_silence", "nudge", idx=6)]
    assert M.double_replies(_cp(rows, turns)) == 1  # first turn answered twice; the second reply then a nudge


def test_closing_thanks_is_not_a_double_reply():
    turns = [_turn("candidate", 1), _turn("agent", 2), _turn("candidate", 3), _turn("agent", 4, thanks=True)]
    assert M.double_replies(_cp([], turns)) == 0


def test_wrong_move_on_without_content():
    rows = [_row(1, "qa_start", main=0), _row(10, "qa_answer", main=1)]
    short = [_turn("candidate", 5, words=3)]
    assert M.wrong_move_ons(_cp(rows, short)) == 1
    assert M.wrong_move_ons(_cp(rows, [_turn("candidate", 5, words=20)])) == 0
    sanctioned = [_row(1, "qa_start", main=0), _row(10, "qa_answer", "no_answer", main=1)]
    assert M.wrong_move_ons(_cp(sanctioned, short)) == 0


def test_move_on_after_silence_needs_a_nudge_first():
    no_nudge = [_row(1, "qa_start", main=0), _row(40, "qa_silence", main=1)]
    assert M.wrong_move_ons(_cp(no_nudge, [])) == 1
    nudged = [_row(1, "qa_start", main=0), _row(35, "qa_silence", "nudge"), _row(70, "qa_silence", main=1)]
    assert M.wrong_move_ons(_cp(nudged, [])) == 0


def test_encouragement_is_the_nudge_and_the_chance_for_the_move_on():  # KL
    # silence right after the encouragement: moved on at the first tick, no nudge needed
    silent = [_row(1, "qa_start", main=0), _row(35, "qa_answer", "encourage_unknown"),
              _row(70, "qa_silence", "admits_unknown", main=1)]
    assert M.wrong_move_ons(_cp(silent, [_turn("candidate", 30, words=3)])) == 0
    # a short real attempt after the encouragement, then a normal move-on (not no_answer / admits_unknown)
    attempt = [_row(1, "qa_start", main=0), _row(35, "qa_answer", "encourage_unknown"), _row(50, "qa_answer", main=1)]
    short = [_turn("candidate", 30, words=3), _turn("candidate", 45, words=4)]
    assert M.wrong_move_ons(_cp(attempt, short)) == 0
    plain = [_row(1, "qa_start", main=0), _row(50, "qa_answer", main=1)]  # the same short answer, no encouragement
    assert M.wrong_move_ons(_cp(plain, short)) == 1


def test_encouragement_is_no_nudge_once_a_reask_came_after_it():  # KL fix round 1 (M5)
    rows = [_row(1, "qa_start", main=0), _row(35, "qa_answer", "encourage_unknown"), _row(50, "rejoin", "reask"),
            _row(55, "qa_silence", "admits_unknown", main=1)]
    assert M.wrong_move_ons(_cp(rows, [_turn("candidate", 30, words=3)])) == 1
    nudged = [*rows[:3], _row(52, "qa_silence", "nudge"), rows[3]]
    assert M.wrong_move_ons(_cp(nudged, [_turn("candidate", 30, words=3)])) == 0  # a real nudge still counts
    plain = [rows[0], rows[1], rows[3]]  # no re-ask: the encouragement is the nudge
    assert M.wrong_move_ons(_cp(plain, [_turn("candidate", 30, words=3)])) == 0


def test_not_measured_without_checkpoint():
    m = M.compute(M.Evidence(_ev("run10_two_reminders.log")))
    u = m["unacceptable"]
    assert u["double_replies"] is None and u["wrong_move_ons"] is None and u["ended_by_error"] is None
    assert any("not measured" in n for n in m["notes"])
    assert "n/m" in M.to_markdown(m)


def test_ended_by_error():
    assert M.ended_by_error({"state": "failed"}) is True
    assert M.ended_by_error({"state": "evaluating", "end_reason": "agent_failed"}) is True
    assert M.ended_by_error({"state": "evaluating", "end_reason": None}) is False


def test_percentile_and_recall():
    assert M.percentile([1, 2, 3, 4], 50) == 2.5
    assert M.percentile([], 95) is None
    assert M.word_recall("Dạ có ạ.", "dạ có") == 2 / 3
    assert M.word_recall("", "x") == 1.0


def test_window_slices_events_and_checkpoint():
    ev = M.Evidence(_ev("run10_two_reminders.log"), checkpoint=json.loads((FX / "run10_checkpoint.json").read_text()))
    t0 = M.iso_to_epoch("2026-11-09T20:50:50Z")
    w = ev.window(t0, t0 + 30)
    assert M.compute(w)["compare"]["turns_sent"] == 1
    assert len(w.checkpoint["turns"]) == 2 and w.checkpoint["_sliced"]


def test_combine_sums_counts_and_pools_latencies():
    a = M.compute(M.Evidence(_ev("run10_two_reminders.log")))
    b = M.compute(M.Evidence(_ev("run5_lost_turn.log")))
    run = M.combine([a, b])
    assert run["unacceptable"]["lost_turns"] == a["unacceptable"]["lost_turns"] + b["unacceptable"]["lost_turns"] == 1
    assert run["compare"]["stt"]["ok"] == a["compare"]["stt"]["ok"] + b["compare"]["stt"]["ok"]
    assert run["compare"]["answered_in_s"]["n"] == a["compare"]["answered_in_s"]["n"] + b["compare"]["answered_in_s"]["n"]
    assert run["unacceptable"]["ended_by_error"] is None  # neither session had a checkpoint
    assert "n/m" in M.to_markdown(run)


def test_real_run_second_half_never_became_a_vad_segment():
    """base1 session A, S4: the reminder came right after clip 2; only clip 1 ever got a vad segment and an STT
    request, and no log line says the second half was dropped. Only the bot timeline knows."""
    ev = _ev("base1_s4_second_half_lost.log")
    tl = M.load_timeline((FX / "base1_s4_timeline.jsonl").read_text())
    assert [n for _, _, n in M.speech_clips(tl)] == ["s4a", "s4b"]
    assert M.lost_turns(ev)["count"] == 0  # the logs alone look clean
    lost = M.lost_turns(ev, tl)
    assert lost == {"count": 1, "causes": ["clip_without_vad"]}


def test_noise_and_muted_clips_are_not_speech_clips():
    tl = [{"t": "2026-11-09T20:00:00.000Z", "ev": "clip_first_frame", "clip": "knock", "muted": False},
          {"t": "2026-11-09T20:00:01.000Z", "ev": "clip_last_frame", "clip": "knock", "muted": False},
          {"t": "2026-11-09T20:00:02.000Z", "ev": "clip_first_frame", "clip": "long", "muted": True},
          {"t": "2026-11-09T20:00:09.000Z", "ev": "clip_last_frame", "clip": "long", "muted": True}]
    assert M.speech_clips(tl) == []


def test_thanks_line_of_the_orchestrator_is_matched():
    ev = _ev("base1_thanks_line.log")
    assert len(M._grab(ev, "thanks", "orchestrator")) == 1


# ---------- live run g2: a FINAL that never reached a sent turn ----------

def _fin(sec, chars):
    return (sec, "worker", "INFO", f"stt final: {chars} chars, 0.80 s after end of speech")


def test_lost_turns_counts_undelivered_warning():
    ev = _synthetic([
        (1, "worker", "INFO", "vad segment: 3.00 s"), _fin(2, 50),
        (2.1, "worker", "INFO", "candidate turn sent (49 chars)"),
        (20, "worker", "WARNING", "candidate text not delivered: 2 segments, 140 chars"),
    ])
    assert M.lost_turns(ev) == {"count": 1, "causes": ["text_not_delivered"]}
    clean = _synthetic([(1, "worker", "INFO", "vad segment: 3.00 s"), _fin(2, 50),
                        (2.1, "worker", "INFO", "candidate turn sent (49 chars)")])
    assert M.lost_turns(clean)["count"] == 0


def test_lost_turns_detects_final_missing_from_sent_turn():
    """The g2 pattern: seg 2's FINAL came right after LiveKit's commit, a later sent line (seg 1 only, 65 of 66
    chars) hides it from the old 'some delivery within 25 s' test."""
    ev = _synthetic([
        (1, "worker", "INFO", "vad segment: 4.50 s"), _fin(2, 66),
        (7, "worker", "INFO", "vad segment: 5.41 s"), _fin(8.0, 70),
        (8.02, "worker", "INFO", "candidate turn sent (65 chars)"),
    ])
    assert M.lost_turns(ev) == {"count": 1, "causes": ["final_missing_from_turn"]}


def test_a_second_final_delivered_by_a_later_turn_is_not_missing():
    ev = _synthetic([
        (1, "worker", "INFO", "vad segment: 4.50 s"), _fin(2, 66),
        (7, "worker", "INFO", "vad segment: 5.41 s"), _fin(8.0, 70),
        (8.02, "worker", "INFO", "candidate turn sent (65 chars)"),
        (9.5, "worker", "INFO", "candidate turn held for merging (69 chars)"),
    ])
    assert M.lost_turns(ev)["count"] == 0


def test_finals_inside_one_turn_a_fixed_length_and_drops_are_not_missing():
    two_in_one = _synthetic([_fin(2, 60), _fin(5, 60), (6, "worker", "INFO", "candidate turn sent (121 chars)")])
    assert M.lost_turns(two_in_one)["count"] == 0
    fixed = _synthetic([_fin(2, 50), (2.1, "worker", "INFO", "candidate turn sent (45 chars)")])  # words replaced
    assert M.lost_turns(fixed)["count"] == 0
    dropped = _synthetic([  # an invented line dropped between two real finals
        _fin(2, 66), _fin(4, 20), (4, "worker", "INFO", "dropped a hallucinated STT transcript (20 chars)"),
        (4.5, "worker", "INFO", "candidate turn sent (65 chars)")])
    assert M.lost_turns(dropped)["count"] == 0
    turn_drop = _synthetic([_fin(2, 30), _fin(3, 30),
                            (3.2, "worker", "INFO", "dropped a hallucinated turn (61 chars)")])
    assert M.lost_turns(turn_drop)["count"] == 0
    unsure = _synthetic([_fin(2, 90), (2.1, "worker", "INFO", "candidate turn sent (20 chars)")])
    assert M.lost_turns(unsure)["count"] == 0  # no prefix of the finals fits the turn: no judgement


def test_a_fixed_turn_with_a_short_trailing_final_is_not_missing():
    """Fixer ON: 50 + 12 raw chars delivered as one 53-char turn (a fix shrank it). The earliest, longest run in
    tolerance holds both finals."""
    ev = _synthetic([_fin(2, 50), _fin(4, 12), (4.2, "worker", "INFO", "candidate turn sent (53 chars)")])
    assert M.lost_turns(ev)["count"] == 0


def test_a_drop_takes_the_final_just_before_it():
    """The drop at 4.0 s belongs to the 20-char final at 4.0 s, not to the 66-char one at 2.0 s: the sent turn
    (65 chars) then holds the 66-char final, and a real missing one after it is still found."""
    ev = _synthetic([
        _fin(2, 66), _fin(4, 20), (4, "worker", "INFO", "dropped a hallucinated STT transcript (20 chars)"),
        _fin(4.4, 70), (4.5, "worker", "INFO", "candidate turn sent (65 chars)"),
    ])
    assert M.finals_missing_from_turns(ev) == [M.iso_to_epoch("2026-11-09T20:50:04.400Z")]


# ------------------------------------------------------------------------------------ ASR fix (Task 12)


def _fix_line(llm, *, replaced=1, suspects=3, llm_ms=None, total_ms=100, failed=False):
    """A line made by the real formatter of the fixer (app/asr_fix/fixer.py), so the regex cannot drift from it."""
    from app.asr_fix.fixer import FixResult
    from app.contracts import AsrReplacement, AsrSegment

    reps = [AsrReplacement(original=f"h{i}", replacement=f"f{i}", layer="match", score=0.9) for i in range(replaced)]
    seg = AsrSegment(raw="x", replacements=reps)
    return FixResult(text="x", segment=seg, suspects=suspects, llm=llm, llm_ms=llm_ms, total_ms=total_ms,
                     failed=failed).log_line()


def test_asr_fix_lines_are_counted():
    lines = [
        (1, "worker", "INFO", _fix_line("ok", replaced=2, llm_ms=300, total_ms=420)),
        (2, "worker", "INFO", _fix_line("timeout", replaced=0, total_ms=900)),
        (3, "worker", "WARNING", _fix_line("off", failed=True, total_ms=50)),
        (4, "worker", "INFO", "asr fix turn: 1 segments, last 420 ms"),
        (5, "worker", "WARNING", "asr fix: vi word list missing, layer 2 Latin-only"),  # guard.py: not a fix line
        (6, "worker", "WARNING", "asr fix failed: ValueError"),  # fixer.py: not a fix line either
        (7, "orchestrator", "INFO", "asr fix: 9 replaced, 9 suspect, llm off, 9 ms total"),  # wrong service
    ]
    a = M.compute(M.Evidence(_synthetic(lines)))["compare"]["asr"]
    assert a["fix_lines"] == 3 and a["turn_lines"] == 1
    assert a["llm_ok"] == 1 and a["llm_timeout"] == 1 and a["llm_error"] == 0 and a["failed"] == 1
    assert a["replaced"] == 2
    assert a["fix_ms_p50"] == 420 and a["fix_ms_p95"] == 852  # 50, 420, 900: linear interpolation
    assert "asr replaced | 2" in M.to_markdown(M.compute(M.Evidence(_synthetic(lines))))


def test_whole_turn_fix_lines_are_turn_lines_not_fix_lines():
    """The whole-turn STT's fix (voice/agent.py ``_deliver_whole``) logs one ``asr fix turn: whole, ...`` line and no
    ``asr fix:`` line: fix_lines stays one per segment, the turn counts once, its replacements apart (final review)."""
    lines = [
        (1, "worker", "INFO", _fix_line("off", replaced=1, total_ms=20)),  # the segments' own fixes
        (2, "worker", "INFO", _fix_line("off", replaced=0, total_ms=10)),
        (3, "worker", "INFO", "asr fix turn: whole, 2 replaced, llm off, 15 ms"),
        (4, "worker", "INFO", "asr fix turn: 2 segments, last 10 ms"),
        (5, "worker", "INFO", "asr fix turn: whole, 0 replaced, llm timeout, 900 ms"),
        (6, "worker", "INFO", "asr fix turn: whole, 40 ms"),  # the line of the branch's first version: counted too
    ]
    a = M.compute(M.Evidence(_synthetic(lines)))["compare"]["asr"]
    assert a["fix_lines"] == 2 and a["replaced"] == 1 and a["fix_ms_p50"] == 15
    assert a["turn_lines"] == 4 and a["whole_lines"] == 3 and a["whole_replaced"] == 2
    md = M.to_markdown(M.compute(M.Evidence(_synthetic(lines))))
    assert "asr fix lines / turn lines (whole) | 2 / 4 (3) |" in md
    pooled = M.combine([M.compute(M.Evidence(_synthetic(lines)))] * 2)["compare"]["asr"]
    assert pooled["whole_lines"] == 6 and pooled["whole_replaced"] == 4


def test_asr_fix_real_log_lines_are_matched():
    for line, key in ((_fix_line("ok", llm_ms=210, total_ms=250), "llm_ok"), (_fix_line("error"), "llm_error"),
                      (_fix_line("off", replaced=0), None), (_fix_line("skipped", replaced=0), None)):
        a = M.compute(M.Evidence(_synthetic([(1, "worker", "INFO", line)])))["compare"]["asr"]
        assert a["fix_lines"] == 1 and a["failed"] == 0, line
        assert all(a[k] == 0 for k in ("llm_ok", "llm_timeout", "llm_error") if k != key), line
        if key:
            assert a[key] == 1, line


def test_combine_pools_asr_fix_numbers():
    one = M.compute(M.Evidence(_synthetic([(1, "worker", "INFO", _fix_line("ok", llm_ms=1, total_ms=100))])))
    two = M.compute(M.Evidence(_synthetic([(1, "worker", "INFO", _fix_line("error", total_ms=300))])))
    a = M.combine([one, two])["compare"]["asr"]
    assert a["fix_lines"] == 2 and a["llm_ok"] == 1 and a["llm_error"] == 1 and a["fix_ms_p50"] == 200


def _asr_cp(*raws):
    return {"state": "ended", "asr_log": [{"turn_index": i, "ts": 10.0 + i, "segments": [{"raw": r}]}
                                          for i, r in enumerate(raws)]}


def test_raw_asr_text_in_logs_counts_as_leak():
    hist = [{"role": "candidate", "content": "em dùng chroma db để lưu vector"}]  # the fixed text
    cp = _asr_cp("em dùng crom đi bi để lưu vector")  # what the STT heard
    logs = _synthetic([(1, "worker", "DEBUG", "item: crom đi bi để lưu")])  # raw words only, 3-gram
    assert M.leaked_chars(hist, logs) == 0  # the fixed text is not in the logs
    raws = M.asr_raw_texts(cp)
    assert raws == ["em dùng crom đi bi để lưu vector"]
    assert M.leaked_chars(hist, logs, raws) == len("crom") + len("đi") + len("bi") + len("để") + len("lưu")
    m = M.compute(M.Evidence(logs, history=hist, checkpoint=cp))
    assert m["unacceptable"]["leaked_chars"] > 0


def test_old_evidence_without_asr_log_scores_the_same():
    hist = [{"role": "candidate", "content": "Dạ vâng, em từng làm dự án RAG."}]
    leaky = _synthetic([(1, "worker", "DEBUG", "item: dạ vâng em từng")])
    assert M.asr_raw_texts(None) == [] and M.asr_raw_texts({"state": "ended"}) == []
    assert M.leaked_chars(hist, leaky, M.asr_raw_texts({"state": "ended"})) == M.leaked_chars(hist, leaky)
    assert M.compute(M.Evidence(leaky, history=hist, checkpoint={"state": "ended"}))["unacceptable"][
        "leaked_chars"] == M.leaked_chars(hist, leaky)


def test_window_slices_the_asr_log():
    ev = M.Evidence([], checkpoint=_asr_cp("a b c", "d e f", "g h i"))
    w = ev.window(10.5, 11.5)
    assert [e["turn_index"] for e in w.checkpoint["asr_log"]] == [1]


def test_dump_keeps_only_the_raw_text_of_the_asr_log():
    from evaluation.live_session.checkpoint_dump import asr_log_rows

    ctx = {"asr_log": [{"turn_index": 2, "ts": 5.0, "segments": [
        {"raw": "xin chào", "replacements": [{"original": "a", "replacement": "b"}]}, {"raw": "tạm biệt", "replacements": []}]}]}
    assert asr_log_rows(ctx) == [{"turn_index": 2, "ts": 5.0, "segments": [{"raw": "xin chào"}, {"raw": "tạm biệt"}]}]
    assert asr_log_rows({}) == []


def test_silent_proctoring_log_lines_are_counted_and_the_failed_push_is_no_log_error():
    """Until the backend has route B14 every push answers 404: the worker's WARNING line is a count, not an error."""
    ev = _synthetic([
        (1, "worker", "INFO", "proctoring violation: gaze_away (high)"),
        (2, "worker", "INFO", "proctoring violation: gaze_away (high)"),
        (3, "worker", "INFO", "proctoring checkpoints pushed: 2"),
        (4, "worker", "WARNING", "proctoring checkpoints push failed: 1"),
        (5, "worker", "WARNING", "proctoring checkpoints push failed: 3"),
    ])
    m = M.compute(M.Evidence(ev))
    c = m["compare"]
    assert (c["signals_received"], c["checkpoints_pushed"], c["checkpoints_push_failed"]) == (2, 2, 4)
    assert c["reminders_spoken"] == 0
    assert m["unacceptable"]["log_errors"] == 0 and m["unacceptable_total"] == 0
    md = M.to_markdown(m)
    assert "| proctoring checkpoints pushed / failed | 2 / 4 |" in md
    assert "reminders spoken (must be 0) | 2 / 0 |" in md


def test_combine_and_markdown_read_a_result_saved_before_silent_proctoring():
    old = M.compute(M.Evidence(_ev("run10_two_reminders.log")))
    for k in ("signals_received", "checkpoints_pushed", "checkpoints_push_failed"):
        del old["compare"][k]
    old["compare"]["reminders_received"] = 2
    run = M.combine([old, old])
    assert run["compare"]["signals_received"] == 4 and run["compare"]["checkpoints_pushed"] == 0
    assert "| proctoring checkpoints pushed / failed | 0 / 0 |" in M.to_markdown(run)


def test_report_stt_lines_are_counted():
    """The report STT's worker lines (voice/report_stt.py, voice/agent.py): SYNTHETIC, from the format strings."""
    lines = [
        (1, "worker", "INFO", "report stt: on"),
        (2, "worker", "INFO", "report stt: ok 5600 ms, 42 KB"),
        (3, "worker", "INFO", "report stt: ok 7800 ms, 120 KB"),
        (4, "worker", "INFO", "report stt: ok 4400 ms, 10 KB"),
        (5, "worker", "INFO", "report stt: failed (rate_limited)"),
        (6, "worker", "INFO", "report stt: failed (http_401)"),
        (7, "worker", "INFO", "report stt: skipped (split)"),
        (8, "worker", "INFO", "report stt: skipped (pending)"),
        (9, "worker", "INFO", "report stt: skipped (split)"),
        (10, "worker", "INFO", "report stt: revision rejected"),
        (11, "worker", "WARNING", "report stt: revision not sent (RuntimeError)"),
        (12, "worker", "INFO", "report stt: drain 1/3"),
        (13, "orchestrator", "INFO", "report stt: ok 1 ms, 1 KB"),  # wrong service
    ]
    m = M.compute(M.Evidence(_synthetic(lines)))
    r = m["compare"]["report_stt"]
    assert r["ok"] == 3 and r["ms_p50"] == 5600 and r["kb_total"] == 172
    assert r["failed"] == {"rate_limited": 1, "http_401": 1}
    assert r["skipped"] == {"split": 2, "pending": 1}
    assert r["rejected"] == 1 and r["not_sent"] == 1
    assert r["drained"] == 1 and r["drain_total"] == 3
    md = M.to_markdown(m)
    assert "| report stt ok / failed / skipped / rejected / not sent | 3 / 2 / 3 / 1 / 1 |" in md
    assert "| report stt drain done / total | 1 / 3 |" in md
    pooled = M.combine([m, m])["compare"]["report_stt"]
    assert pooled["ok"] == 6 and pooled["failed"] == {"rate_limited": 2, "http_401": 2} and pooled["ms_p50"] == 5600
    assert pooled["drained"] == 2 and pooled["drain_total"] == 6


def test_report_stt_assemblyai_copy_lines_are_counted():
    """AssemblyAI's copy (app/infra/stt/assemblyai.py, voice/report_stt.py): SYNTHETIC, from the format strings."""
    lines = [
        (1, "worker", "INFO", "report stt: cleanup (deleted)"),
        (2, "worker", "INFO", "report stt: cleanup (deleted)"),
        (3, "worker", "INFO", "report stt: cleanup (gone)"),
        (4, "worker", "INFO", "report stt: cleanup (gave_up)"),
        (5, "worker", "INFO", "report stt: cleanup (failed)"),
        (6, "worker", "INFO", "report stt: undeletable (no_id)"),
        (7, "worker", "INFO", "report stt: pending delete saved 2"),
        (8, "worker", "WARNING", "report stt: pending delete not saved 3 (TimeoutError)"),
        (9, "worker", "INFO", "report stt: sweep 3/4"),
        (10, "worker", "INFO", "report stt: skipped (speaking)"),
    ]
    m = M.compute(M.Evidence(_synthetic(lines)))
    r = m["compare"]["report_stt"]
    assert r["cleanup"] == {"deleted": 2, "gone": 1, "gave_up": 1, "failed": 1}
    assert r["undeletable"] == {"no_id": 1} and r["skipped"] == {"speaking": 1}
    assert r["pending_saved"] == 2 and r["pending_lost"] == 3 and r["swept"] == 3 and r["sweep_total"] == 4
    md = M.to_markdown(m)
    assert ("| report stt AssemblyAI copy: cleanup deleted / not deleted, pending saved / not saved, no id | "
            "3 / 2, 2 / 3, 1 |") in md
    assert "| report stt sweep deleted / total | 3 / 4 |" in md
    pooled = M.combine([m, m])["compare"]["report_stt"]
    assert pooled["cleanup"]["deleted"] == 4 and pooled["undeletable"] == {"no_id": 2}
    assert pooled["pending_saved"] == 4 and pooled["swept"] == 6 and pooled["sweep_total"] == 8


def test_report_stt_absent_from_old_results_and_logs():
    m = M.compute(M.Evidence(_ev("run10_two_reminders.log")))
    r = m["compare"]["report_stt"]
    assert r["ok"] == 0 and r["failed"] == {} and r["ms_p50"] is None
    old = dict(m, compare={k: v for k, v in m["compare"].items() if k != "report_stt"})
    old["raw"] = {k: v for k, v in m["raw"].items() if k != "report_stt_ms"}
    run = M.combine([old, old])  # results saved before the report STT lack the key
    assert run["compare"]["report_stt"]["ok"] == 0
    assert "report stt" not in M.to_markdown(old)
    assert "| report stt ok / failed / skipped / rejected / not sent | 0 / 0 / 0 / 0 / 0 |" in M.to_markdown(run)
    # a result saved before the AssemblyAI-copy keys: its markdown still renders
    early = dict(m, compare=dict(m["compare"], report_stt={k: v for k, v in r.items() if k in (
        "ok", "failed", "skipped", "rejected", "not_sent", "drained", "drain_total", "kb_total", "ms_p50", "ms_p95")}))
    assert "| report stt sweep deleted / total | 0 / 0 |" in M.to_markdown(early)
    assert M.combine([early, early])["compare"]["report_stt"]["cleanup"] == {}
