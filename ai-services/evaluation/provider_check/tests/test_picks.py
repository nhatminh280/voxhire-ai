import json

from evaluation.followup_replay.tests.helpers import MAIN, default_turns, log_line, make_context
from evaluation.provider_check import picks


def _write(tmp_path, specs, name="log.jsonl"):
    """specs: (interview_id, ts, k, move, agent, extra_messages, answer)."""
    lines = []
    for iid, ts, k, move, agent, extra, answer in specs:
        ctx = make_context(k=k, turns=default_turns(answer=answer))
        lines.append(log_line(iid=iid, ts=ts, context=ctx, move=move, agent=agent, extra_messages=extra,
                              call_id=f"{iid}-{ts}"))
    path = tmp_path / name
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _spec(iid, ts, k=2, move="dig", agent="interview", extra=0, answer=None):
    return (iid, ts, k, move, agent, extra, answer or f"Tụi mình dùng Zorbex lần {iid}{ts}.")


def test_picks_only_interview_calls_with_the_wanted_moves_and_exact_two_messages(tmp_path):
    log = _write(tmp_path, [
        _spec("m-a", 1.0, move="dig"), _spec("m-a", 2.0, move="clarify"), _spec("m-a", 3.0, move="next"),
        _spec("m-a", 4.0, move="lower"),
        _spec("m-a", 5.0, move="challenge"), _spec("m-a", 6.0, move="dig", agent="interview_fallback"),
        _spec("m-a", 7.0, move="dig", extra=2),
    ])
    got = picks.pick_points([log], 10)
    assert sorted(p.logged_move for p in got) == ["clarify", "dig", "lower", "next"]


def test_keeps_the_logged_system_and_user_message_as_logged(tmp_path):
    log = _write(tmp_path, [_spec("m-a", 1.0)])
    (p,) = picks.pick_points([log], 5)
    assert p.messages == [{"role": "system", "content": "SYSTEM"}, {"role": "user", "content": p.user_message}]
    assert p.context == p.user_message.removesuffix(picks.TAIL)
    assert MAIN in p.parsed.agent_lines


def test_identical_contexts_are_kept_once_even_across_logs(tmp_path):
    a = _write(tmp_path, [_spec("m-a", 1.0, answer="x y")], "a.jsonl")
    b = _write(tmp_path, [_spec("m-a", 9.0, answer="x y")], "b.jsonl")
    assert len(picks.pick_points([a, b], 5)) == 1


def test_person_sessions_first_and_spread_across_sessions(tmp_path):
    specs = [_spec("m-a", float(i), k=i + 1) for i in range(1, 5)]
    specs += [_spec("m-b", 10.0 + i, k=i + 1) for i in range(1, 3)]
    specs += [_spec("qa-sim-1", 20.0 + i, k=i + 1) for i in range(1, 4)]
    log = _write(tmp_path, specs)
    got = picks.pick_points([log], 4)
    assert [p.interview_id for p in got] == ["m-a", "m-b", "m-a", "m-b"]
    assert all(p.human for p in got)
    more = picks.pick_points([log], 8)  # person points run out: simulated ones fill the rest
    assert [p.human for p in more] == [True] * 6 + [False] * 2


def test_point_id_is_a_stable_digest_of_the_context(tmp_path):
    log = _write(tmp_path, [_spec("m-a", 1.0)])
    assert picks.pick_points([log], 1)[0].id == picks.pick_points([log], 1)[0].id
    assert len(picks.pick_points([log], 1)[0].id) == 10
