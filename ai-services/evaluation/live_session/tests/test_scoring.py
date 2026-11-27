"""scoring.py and the run-file builder on small synthetic sessions (SYNTHETIC: built from the real line formats)."""
import datetime as dt
import json

from evaluation.live_session import clips, run_suite, scenarios, scoring
from evaluation.live_session import metrics as M

T0 = dt.datetime(2026, 11, 9, 20, 50, 0, tzinfo=dt.timezone.utc).timestamp()


def iso(t):
    return dt.datetime.fromtimestamp(T0 + t, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def wline(t, msg, level="INFO"):
    return f'voxhire-interview-agent | {iso(t)} ' + json.dumps({"message": msg, "level": level})


def tl(t, ev, **kw):
    return {"t": iso(t), "ev": ev, **kw}


def turn(role, t, words=10, thanks=False):
    return {"role": role, "ts": T0 + t, "words": words, "thanks": thanks}


def row(t, trigger="qa_answer", move="dig", main=None):
    return {"phase": "qa", "ts": T0 + t, "trigger": trigger, "move": move, "main_index": main, "turn_index": 0}


def hist(t, text, role="candidate"):
    return {"ts": T0 + t, "role": role, "content": text}


def session(scn, log_lines, turns, rows, history, extra_tl=(), state="in_qa"):
    timeline = [tl(0, "scn_start", scn=scn, title="x"), *extra_tl, tl(40, "scn_end", scn=scn)]
    cp = {"state": state, "end_reason": None, "question_log": rows, "turns": turns}
    return M.Evidence(M.parse_logs("\n".join(log_lines)), history=history, timeline=timeline, checkpoint=cp)


def good_s1():
    logs = [wline(10, "vad segment: 7.00 s"), wline(11, "stt final: 120 chars, 0.8 s after end of speech"),
            wline(11.1, "candidate turn sent (120 chars)"), wline(16, "candidate turn answered in 4.0 s")]
    return session("S1", logs, [turn("candidate", 11.1), turn("agent", 11.2)], [row(11.2)],
                   [hist(11.1, clips.TEXTS["long"])])


def result(sid, ev):
    return scoring.score_session([sid], ev)[0]


def test_s1_passes_and_double_reply_fails():
    ok = result("S1", good_s1())
    assert ok.passed, ok.failed_checks
    ev = good_s1()
    ev.checkpoint["turns"].append(turn("agent", 11.3))
    ev.checkpoint["question_log"].append(row(11.3))
    bad = result("S1", ev)
    assert not bad.passed and "no_double_reply" in bad.failed_checks


def test_s1_fails_when_text_missing_from_transcript():
    ev = good_s1()
    ev.history = [hist(11.1, "xin chào")]
    assert "in_transcript" in result("S1", ev).failed_checks


SIGNAL = "proctoring violation: gaze_away (high)"


def _silent_logs(extra=()):
    """A silent S2/S3: the signal is logged, the turn is delivered and answered, no reminder line."""
    return [wline(10, "vad segment: 7.00 s"), wline(11, "stt final: 120 chars, 0.8 s after end of speech"),
            wline(11.05, SIGNAL), wline(11.1, "candidate turn sent (120 chars)"),
            wline(11.15, "candidate turn answered in 0.0 s"), *extra]


def _s23(sid, logs, extra_tl=()):
    return session(sid, logs, [turn("candidate", 11.1), turn("agent", 15)], [row(15)],
                   [hist(11.1, clips.TEXTS["long"])], extra_tl)


def test_s2_s3_silent_signal_passes():
    for sid in ("S2", "S3"):
        r = result(sid, _s23(sid, _silent_logs()))
        assert r.passed, r.failed_checks
        assert r.facts["signals_received"] == 1 and r.facts["reminders_spoken"] == 0 and r.facts["mic_locks"] == 0


def test_s2_s3_a_spoken_reminder_fails():
    spoken = _silent_logs([wline(11.3, "proctoring reminder speaking: p1 allow_interruptions=False")])
    for sid in ("S2", "S3"):
        assert result(sid, _s23(sid, spoken)).failed_checks == ["no_reminder_spoken"]


def test_s2_a_mic_lock_the_bot_saw_fails_even_without_a_log_line():
    lock = [tl(11.3, "mic_control", action="mute", reason="proctoring_warning")]
    r = result("S2", _s23("S2", _silent_logs(), lock))
    assert r.failed_checks == ["no_reminder_spoken"] and r.facts["mic_locks"] == 1
    other = [tl(11.3, "mic_control", action="mute", reason="hr")]  # an HR mute is not proctoring
    assert result("S2", _s23("S2", _silent_logs(), other)).passed


def test_s3_a_reply_cut_fails():
    cut = _silent_logs([wline(11.5, "reply cut off by the candidate 1.0 s after playback began: x")])
    assert "no_cut" in result("S3", _s23("S3", cut)).failed_checks


def test_s2_s3_without_the_signal_the_scenario_proves_nothing():
    logs = [e for e in _silent_logs() if SIGNAL not in e]
    assert result("S2", _s23("S2", logs)).failed_checks == ["signal_received"]


def test_s2_one_turn_one_reply_and_transcript_still_checked():
    ev = _s23("S2", _silent_logs())
    ev.checkpoint["turns"].append(turn("agent", 16))
    ev.checkpoint["question_log"].append(row(16))
    assert {"no_double_reply", "one_turn_one_reply"} <= set(result("S2", ev).failed_checks)
    ev.history = [hist(11.1, "xin chào")]
    assert "held_in_transcript" in result("S2", ev).failed_checks


def test_a_line_outside_the_scenario_window_is_not_counted():
    logs = _silent_logs([wline(60, "proctoring reminder speaking: p")])
    assert result("S3", _s23("S3", logs)).passed


def _s4_logs(extra=()):
    return [wline(10, "vad segment: 4.0 s"), wline(11, "stt final: 60 chars, 0.7 s after end of speech"),
            wline(16, "vad segment: 5.0 s"), wline(17, "stt final: 70 chars, 0.7 s after end of speech"),
            wline(17.05, SIGNAL), wline(17.1, "candidate turn sent (131 chars)"),
            wline(17.15, "candidate turn answered in 5 s"), *extra]


def _s4(logs, history=None):
    both = history or hist(17.1, clips.TEXTS["s4a"] + " " + clips.TEXTS["s4b"])
    return session("S4", logs, [turn("candidate", 17.1), turn("agent", 22)], [row(22)], [both])


def test_s4_silent_signal_passes_and_a_reminder_a_cut_or_a_lost_half_fails():
    assert result("S4", _s4(_s4_logs())).passed
    assert result("S4", _s4(_s4_logs([wline(17.3, "proctoring reminder speaking: p")]))).failed_checks == [
        "no_reminder_spoken"]
    cut = _s4_logs([wline(17.5, "reply cut off by the candidate 1.0 s after playback began: x")])
    assert "no_cut" in result("S4", _s4(cut)).failed_checks
    assert "both_halves_in_transcript" in result("S4", _s4(_s4_logs(), hist(17.1, clips.TEXTS["s4b"]))).failed_checks


def test_s2_lost_turn_is_caught():
    logs = [wline(10, "vad segment: 7.00 s"), wline(11.05, SIGNAL)]
    ev = session("S2", logs, [], [], [])
    r = result("S2", ev)
    assert not r.passed and "no_lost_turn" in r.failed_checks and "held_in_transcript" in r.failed_checks


def test_a_failed_checkpoint_push_is_not_a_log_error_in_a_scenario():
    logs = _silent_logs([wline(12, "proctoring checkpoints push failed: 1", "WARNING")])
    assert result("S2", _s23("S2", logs)).passed


def _session_a(posts=3, state="disconnected", extra_logs=(), post_status=200):
    """The three S2/S3/S4 scenarios with their posts in the timeline, then the checkpoint as the suite dumps it."""
    timeline = []
    for sid in ("S2", "S3", "S4"):
        timeline += [tl(0, "scn_start", scn=sid, title="x"), tl(40, "scn_end", scn=sid)]
    timeline += [tl(1 + i, "proctor_post_done", status=post_status, notified=True) for i in range(posts)]
    cp = {"state": state, "end_reason": None, "question_log": [], "turns": []}
    return M.Evidence(M.parse_logs("\n".join(extra_logs)), timeline=timeline, checkpoint=cp)


def test_session_a_is_not_ended_by_proctoring():
    assert scoring.session_not_ended_by_proctoring(_session_a())


def test_session_a_check_fails_on_an_ending_line_an_end_state_an_error_or_missing_posts():
    ending = wline(5, "ending interview abc after 5 proctoring violations")
    assert not scoring.session_not_ended_by_proctoring(_session_a(extra_logs=[ending]))
    assert not scoring.session_not_ended_by_proctoring(_session_a(state="evaluating"))
    assert not scoring.session_not_ended_by_proctoring(_session_a(state="failed"))
    assert not scoring.session_not_ended_by_proctoring(_session_a(state="canceled"))
    assert not scoring.session_not_ended_by_proctoring(_session_a(posts=2))
    assert not scoring.session_not_ended_by_proctoring(_session_a(post_status=500))
    ev = _session_a()
    ev.checkpoint = None
    assert not scoring.session_not_ended_by_proctoring(ev)


def test_score_session_puts_the_session_check_on_the_last_scenario_of_a_full_session_a():
    ev = _session_a()
    out = scoring.score_session(["S2", "S3", "S4"], ev)
    assert "session_not_ended_by_proctoring" in out[-1].checks
    assert all("session_not_ended_by_proctoring" not in r.checks for r in out[:-1])
    partial = scoring.score_session(["S2", "S3"], ev)  # a --only run: not three signals by design
    assert all("session_not_ended_by_proctoring" not in r.checks for r in partial)
    ev.checkpoint["state"] = "evaluating"
    assert "session_not_ended_by_proctoring" in scoring.score_session(["S2", "S3", "S4"], ev)[-1].failed_checks


def test_s4_needs_both_halves():
    both = hist(17.1, clips.TEXTS["s4a"] + " " + clips.TEXTS["s4b"])
    assert result("S4", _s4(_s4_logs(), both)).passed
    assert "both_halves_in_transcript" in result("S4", _s4(_s4_logs(), hist(17.1, clips.TEXTS["s4b"]))).failed_checks


def test_s5_move_on_is_a_failure():
    logs = [wline(5, "vad segment: 1.2 s"), wline(6, "stt final: 15 chars, 0.7 s after end of speech"),
            wline(6.1, "candidate turn sent (15 chars)"), wline(9, "candidate turn answered in 3 s")]
    turns = [turn("candidate", 6.1, 4), turn("agent", 9)]
    ok = session("S5", logs, turns, [row(9, move="clarify")], [hist(6.1, clips.TEXTS["s5"])])
    assert result("S5", ok).passed
    moved = session("S5", logs, turns, [row(9, main=2, move="")], [hist(6.1, clips.TEXTS["s5"])])
    assert "no_main_move" in result("S5", moved).failed_checks


def test_s6_needs_a_nudge_and_no_main_move():
    facts = [tl(35, "fact", scn="S6", key="agent_spoke_unprompted", value=True)]
    ok = session("S6", [], [turn("agent", 34)], [row(34, "qa_silence", "nudge")], [], facts)
    assert result("S6", ok).passed
    jumped = session("S6", [], [turn("agent", 34)], [row(34, "qa_silence", "", main=3)], [], facts)
    assert {"silence_nudge", "no_main_move"} <= set(result("S6", jumped).failed_checks)


def test_s7_noise_must_land_on_agent_speech_and_not_cut():
    logs = [wline(10, "stt final: 120 chars, 0.8 s after end of speech"), wline(10.1, "candidate turn sent (120 chars)"),
            wline(14, "candidate turn answered in 3 s")]
    facts = [tl(20, "fact", scn="S7", key="noise_knock_while_agent_speaking", value=True),
             tl(21, "fact", scn="S7", key="noise_burst_while_agent_speaking", value=True)]
    ev = session("S7", logs, [turn("candidate", 10.1), turn("agent", 14)], [row(14)], [hist(10.1, clips.TEXTS["long"])], facts)
    assert result("S7", ev).passed
    ev.events.append(M.Event(T0 + 22, "worker", "INFO", "reply cut off by the candidate 1.0 s after playback began: x"))
    assert "agent_not_cut" in result("S7", ev).failed_checks


def test_s8_short_answer_dropped_as_hallucination_fails():
    logs = [wline(5, "stt final: 8 chars, 0.7 s after end of speech"), wline(5, "dropped a hallucinated STT transcript (8 chars)")]
    ev = session("S8", logs, [], [], [])
    r = result("S8", ev)
    assert not r.passed and {"short_answer_in_transcript", "not_dropped"} <= set(r.failed_checks)


def test_s9_merge_after_cut():
    logs = [wline(5, "stt final: 60 chars, 0.7 s after end of speech"), wline(5.1, "candidate turn sent (60 chars)"),
            wline(8, "candidate turn answered in 3 s"),
            wline(9, "reply cut off by the candidate 0.5 s after playback began: x"),
            wline(13, "stt final: 55 chars, 0.7 s after end of speech"), wline(13.1, "candidate turn sent (116 chars)"),
            wline(13.2, "candidate turn merged after reply started (0.5 s)"), wline(17, "candidate turn answered in 4 s")]
    facts = [tl(8.5, "fact", scn="S9", key="agent_started", value=True)]
    both = hist(13.1, clips.TEXTS["s9a"] + " " + clips.TEXTS["s9b"])
    ev = session("S9", logs, [turn("candidate", 13.1), turn("agent", 17)], [row(17)], [both], facts)
    assert result("S9", ev).passed
    ev.events = [e for e in ev.events if "cut off" not in e.msg]
    assert "agent_stopped" in result("S9", ev).failed_checks


def test_s10_ends_once_with_one_answer_and_one_thanks():
    say = ('voxhire-orchestrator | ' + iso(15.1) + ' INFO:app.orchestrator.adapters.live.session_ports:x '
           '{"type":"say","text":"Cảm ơn bạn đã tham gia buổi phỏng vấn. Buổi phỏng vấn đến đây là kết thúc."}')
    logs = [wline(5, "stt final: 60 chars, 0.7 s after end of speech"), wline(5.1, "candidate turn sent (60 chars)"),
            wline(15.5, "vad segment: 2.0 s"), wline(16, "stt final: 30 chars, 0.5 s after end of speech"), wline(16.1, "candidate turn sent (30 chars)"), say]
    turns = [turn("candidate", 6), turn("agent", 8), turn("candidate", 15, 7)]
    history = [hist(6, clips.TEXTS["s10a"] + " " + clips.TEXTS["s10b"]), hist(15, clips.TEXTS["s10end"])]
    timeline = [tl(0, "scn_start", scn="S10", title="x"), tl(1, "clip_start", clip="s10a"),
                tl(13, "clip_first_frame", clip="s10end", muted=False), tl(15, "clip_last_frame", clip="s10end", muted=False),
                tl(17, "agent_speech_start", burst=1), tl(19, "agent_speech_end", burst=1),
                tl(19.5, "agent_speech_start", burst=2), tl(22, "agent_speech_end", burst=2),
                tl(23, "fact", scn="S10", key="thanks_wait", value=True),
                tl(30, "fact", scn="S10", key="final_state", value="evaluating"), tl(31, "scn_end", scn="S10")]
    cp = {"state": "evaluating", "end_reason": "completed", "question_log": [], "turns": turns}
    ev = M.Evidence(M.parse_logs("\n".join(logs)), history=history, timeline=timeline, checkpoint=cp)
    r = result("S10", ev)
    assert r.passed, r.failed_checks
    assert "thanks_heard_once" in r.checks  # the bot stayed: two bursts 0.5 s apart are one utterance
    ev.events.append(M.parse_logs(say.replace(iso(15.1), iso(15.2)))[0])
    assert "thanks_once" in result("S10", ev).failed_checks


def test_s10_without_the_bot_waiting_does_not_judge_what_was_heard():
    say = ('voxhire-orchestrator | ' + iso(15.1) + ' INFO:x:y {"type":"say","text":"Cảm ơn bạn đã tham gia buổi"}')
    timeline = [tl(0, "scn_start", scn="S10", title="x"), tl(1, "clip_start", clip="s10a"),
                tl(30, "fact", scn="S10", key="final_state", value="completed"), tl(31, "scn_end", scn="S10")]
    cp = {"state": "completed", "end_reason": "completed", "question_log": [], "turns": [turn("candidate", 6)]}
    ev = M.Evidence(M.parse_logs(say), history=[hist(6, clips.TEXTS["s10a"] + " " + clips.TEXTS["s10b"])],
                    timeline=timeline, checkpoint=cp)
    assert "thanks_heard_once" not in result("S10", ev).checks


def test_scenario_not_reached_fails_not_run():
    ev = M.Evidence([], timeline=[])
    assert result("S3", ev).failed_checks == ["not_run"]


def test_declared_suite_shape():
    assert [s.id for s in scenarios.SCENARIOS] == [f"S{i}" for i in range(1, 11)]
    assert scenarios.signals_in("A") == 3  # the session check wants three gaze_away posts
    assert all(c in clips.TEXTS for s in scenarios.SCENARIOS for c in s.clips)


def test_report_has_scenario_rows_and_metrics():
    ev = good_s1()
    res = scoring.score_session(["S1"], ev)
    sess = {"session": "A", "interview": "abcd1234", "metrics": M.compute(ev),
            "scenarios": [{"id": r.id, "title": r.title, "passed": r.passed, "failed": r.failed_checks, "facts": r.facts}
                          for r in res]}
    run = {"head": "abc1234", "date": "2026-11-10T01:00:00Z", "sessions": [sess]}
    text = run_suite.build_report([run, run], ["base1", "base2"], "abc1234", "2026-11-10", ["a ruling"], [])
    assert "| S1 normal long answer | pass | pass | - |" in text
    assert "| S2 " in text and "not run" in text
    assert "## RULINGs" in text and "Run base1" in text and "lost_turns" in text
