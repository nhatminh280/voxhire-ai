import json

import pytest

from app.agents.interview_core.agent import TAIL
from app.agents.interview_core.context import _KINDS_SHOWN, _kinds_used
from app.orchestrator.config import InterviewRules
from evaluation.followup_replay import points as P
from evaluation.followup_replay.tests.helpers import MAIN, default_turns, log_line, make_context

ANSWER = "Tụi mình dùng Zorbex với chỉ mục Quibble cho cả kho tài liệu."


def test_parse_context_pulls_main_answer_and_cv():
    ctx = make_context(turns=default_turns() + [("fu1", "Bạn chọn Zorbex vì sao?"), ("cand", "Vì nó nhanh hơn Quibble.")])
    p = P.parse_context(ctx)
    assert p.main_question == MAIN
    assert p.main_number == 2
    assert p.cv.startswith("Làm bộ tìm kiếm Zorbex")
    assert p.last_answer == "Vì nó nhanh hơn Quibble."
    assert [t.role for t in p.turns] == ["agent", "cand", "agent", "cand"]
    assert p.agent_lines == [MAIN, "Bạn chọn Zorbex vì sao?"]


def test_parse_context_multiline_candidate_turn():
    ctx = make_context(turns=[("agent", MAIN), ("cand", "dòng một\ndòng hai")])
    assert P.parse_context(ctx).last_answer == "dòng một\ndòng hai"


def test_kinds_line_matches_the_real_context_line():
    from evaluation.qa_flow import run as QA
    spec = QA.load_cases(QA.DEFAULT_CASES)
    case = next(c for c in spec["cases"] if QA.followups_used(c) >= 1)
    ctx = QA.build_context(spec, case)
    kinds = ["why_chose", "steps", "example", "result", "own_role", "difficulty", "how_it_works"] * 3
    log = [q.model_copy(update={"kind": kinds[i % len(kinds)]}) for i, q in enumerate(ctx.question_log)]
    ctx = ctx.model_copy(update={"question_log": log})
    used = [q.kind for q in ctx.question_log if q.kind]
    assert used  # the fixture does carry kinds
    assert P.kinds_line(used) == _kinds_used(ctx, InterviewRules(prompt_version="v8"))


def test_kinds_line_empty_and_capped():
    assert P.kinds_line([]) is None
    many = ["steps"] * 30 + ["result"]
    line = P.kinds_line(many)
    assert line.count("steps") == _KINDS_SHOWN - 1 and line.endswith("(gần nhất: result).")


def test_insert_kinds_line_keeps_everything_else_byte_for_byte():
    ctx = make_context(turns=default_turns())
    user = ctx + TAIL
    out = P.insert_kinds_line(user, ["why_chose", "steps"])
    line = "- **Kiểu hỏi tiếp đã dùng:** why_chose, steps (gần nhất: steps)."
    assert out == make_context(turns=default_turns(), kinds_line=line) + TAIL
    assert P.insert_kinds_line(user, []) == user


def test_insert_kinds_line_rejects_a_message_without_the_turns_section():
    with pytest.raises(ValueError):
        P.insert_kinds_line("no section here", ["steps"])


def test_is_human():
    assert P.is_human("m-r4c-1795449095", P.HUMAN_PREFIXES)
    assert P.is_human("f2032b32-c55b-4cb4-a5ff-33cfa3a4909c", P.HUMAN_PREFIXES)
    assert not P.is_human("qa-sim-ot1_tieng_anh_quota1", P.HUMAN_PREFIXES)
    assert not P.is_human("smoke-lat1-145945", P.HUMAN_PREFIXES)
    assert not P.is_human("4b796d72-8f13-405d-bf9b-90fc3625878c", P.HUMAN_PREFIXES)
    assert P.is_human("zz-live", P.HUMAN_PREFIXES + ("zz-",))


def _write(tmp_path, name, lines):
    path = tmp_path / name
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def test_build_points_filters_dedupes_and_collects_earlier_kinds(tmp_path):
    c1 = make_context(k=1, turns=default_turns())
    c2 = make_context(k=1, turns=default_turns() + [("fu1", "Bạn chọn Zorbex vì sao?"), ("cand", "Vì nhanh.")])
    c3 = make_context(k=2, turns=default_turns())
    lines = [
        log_line(iid="m-live-1", ts=1.0, context=c1, question="Bạn dựa vào đâu để chọn Zorbex?"),
        log_line(iid="m-live-1", ts=2.0, context=c2, question="Khi làm phần đó, bạn gặp khó khăn gì?"),
        log_line(iid="m-live-1", ts=3.0, context=c3, question="Bạn đã làm theo những bước nào?"),
        log_line(iid="m-live-1", ts=3.5, context=c3, extra_messages=2, question="Bạn đã làm theo những bước nào?",
                 call_id="regen"),                                    # regenerated: not a first draft
        log_line(iid="bot-1", ts=4.0, context=c1, question="Cái khác?"),   # same context as the first: deduped
        log_line(iid="bot-2", ts=5.0, context=c3 + "x", move="next", question="Câu kế?"),  # not a follow-up
        log_line(iid="bot-3", ts=6.0, context=c3 + "y", agent="coding"),
        log_line(iid="bot-4", ts=7.0, context=c3 + "z", base_url="https://a.example.test/v1"),
        "not json at all",
    ]
    a = _write(tmp_path, "a.jsonl", lines[:5])
    b = _write(tmp_path, "b.jsonl", lines[5:])
    pts = P.build_points([a, b], P.HUMAN_PREFIXES)
    assert [p.interview_id for p in pts] == ["m-live-1", "m-live-1", "m-live-1"]
    assert [p.human for p in pts] == [True, True, True]
    assert [p.logged_question for p in pts][0].startswith("Bạn dựa vào")
    assert pts[0].earlier == []
    assert pts[1].earlier == [(1, "why_chose")]                 # classified from the first draft's text
    assert pts[2].earlier == [(1, "why_chose"), (1, "difficulty")]
    assert pts[2].main_number == 2
    assert pts[2].user_message == c3 + TAIL


def test_earlier_follow_up_uses_the_regenerated_final_and_a_logged_kind(tmp_path):
    ctx_a = make_context(k=1, turns=default_turns())
    ctx_b = make_context(k=2, turns=default_turns())
    lines = [
        log_line(iid="s1", ts=1.0, context=ctx_a, question="Bạn dựa vào đâu để chọn Zorbex?"),
        # the first draft was blocked: the regenerated reply (same context, longer messages) is the spoken one
        log_line(iid="s1", ts=1.5, context=ctx_a, extra_messages=2, question="Khi làm phần đó, bạn gặp khó khăn gì?",
                 kind="example", call_id="r"),
        log_line(iid="s1", ts=2.0, context=ctx_b, question="Bạn đã làm theo những bước nào?"),
    ]
    pts = P.build_points([_write(tmp_path, "a.jsonl", lines)], ())
    assert [p.human for p in pts] == [False, False]
    assert pts[1].earlier == [(1, "example")]  # logged kind wins over the regex


def test_a_call_without_logged_messages_is_skipped(tmp_path):
    d = json.loads(log_line(iid="s1", ts=1.0, context=make_context(turns=default_turns())))
    d["request_messages"] = None
    assert P.build_points([_write(tmp_path, "a.jsonl", [json.dumps(d)])], ()) == []


def _clean_point(iid, ts, answer):
    ctx = make_context(turns=[("agent", MAIN), ("cand", answer)])
    return P.Point(id=iid, interview_id=iid, ts=ts, human=P.is_human(iid), user_message=ctx + TAIL, logged_move="dig",
                   logged_question="x", main_number=2, earlier=[], parsed=P.parse_context(ctx))


def test_clean_set_is_shared_script_or_recent_person_sessions_with_a_readable_answer(monkeypatch):
    monkeypatch.setattr(P, "readable", lambda text: "đọc được" in text)
    ok, garbled = "câu trả lời đọc được", "câu trả lời lộn xộn"
    after, before = P.CLEAN_SINCE + 60, P.CLEAN_SINCE - 60
    assert P.is_clean(_clean_point("m-stt5b-1", before, ok))           # shared script: any date
    assert P.is_clean(_clean_point("m-live-2", after, ok))             # a person, on/after 21/11
    assert not P.is_clean(_clean_point("m-live-3", before, ok))        # a person, before 21/11
    assert not P.is_clean(_clean_point("qa-sim-4", after, ok))         # simulated
    assert not P.is_clean(_clean_point("m-r4c-5", after, garbled))     # unreadable last answer
    import datetime
    assert datetime.datetime.fromtimestamp(P.CLEAN_SINCE, datetime.timezone(datetime.timedelta(hours=7))).isoformat() \
        == "2026-11-21T00:00:00+07:00"
