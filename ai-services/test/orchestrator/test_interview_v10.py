"""Prompt v10 = v9 without the ``focus`` output field (fewer output tokens): the turn is {move, kind, question}."""

import json

import pytest

from app.agents.interview_core import moves, prompts
from app.agents.interview_core.context import build_context
from app.agents.interview_core.lines import HINT_REFUSAL_QA
from app.agents.interview_core.policy import Scripted, decide
from app.orchestrator.config import InterviewRules
from test.orchestrator.test_interview_v8 import BAD, KIND_LINE, KindFake, _schema, _two_mains_with_kinds
from test.orchestrator.test_live_interview import GOOD, Q0, make_live, qa

R7 = InterviewRules(prompt_version="v7")
R10 = InterviewRules(prompt_version="v10")
FOLDER = prompts.PROMPT_DIR / "interview"


def _turn10():
    return moves.turn_model(moves.moves_for("v10", "qa"), moves.has_kinds("v10", "qa"), moves.has_focus("v10", "qa"))


def test_v10_prompt_has_no_focus_and_differs_from_v9_only_in_qa():
    for phase in ("qa", "code"):
        assert "focus" not in prompts.load_interview_prompt("v10", phase)
    for name in ("common.txt", "code.txt"):
        assert (FOLDER / "v10" / name).read_text("utf-8") == (FOLDER / "v9" / name).read_text("utf-8")
    v9 = (FOLDER / "v9" / "qa.txt").read_text("utf-8").splitlines()
    v10 = (FOLDER / "v10" / "qa.txt").read_text("utf-8").splitlines()
    assert len(v9) == len(v10)
    changed = [(a, b) for a, b in zip(v9, v10) if a != b]
    assert len(changed) == 1 and changed[0][0].startswith("- dig, clarify:") and changed[0][1].startswith("- dig, clarify:")
    line = changed[0][1]
    assert "chọn trước MỘT chi tiết cụ thể trong câu trả lời gần nhất" in line
    assert "hiểu đúng chữ nghe nhầm" in line and "không chép chữ nghe nhầm" in line
    assert "chỉ hỏi về chi tiết đó" in line


def test_v10_schema_is_move_kind_question_all_required():
    assert moves.has_kinds("v10", "qa") and not moves.has_kinds("v10", "code")
    assert not moves.has_focus("v10", "qa") and moves.has_focus("v9", "qa") and moves.has_focus("v8", "qa")
    schema = _turn10().model_json_schema()
    assert list(schema["properties"]) == schema["required"] == ["move", "kind", "question"]
    assert {"type": "null"} in schema["properties"]["kind"]["anyOf"]
    assert _turn10() is moves.turn_model(moves.moves_for("v10", "qa"), True, False)
    v9 = moves.turn_model(moves.moves_for("v9", "qa"), moves.has_kinds("v9", "qa"), moves.has_focus("v9", "qa"))
    assert v9 is not _turn10() and list(v9.model_json_schema()["properties"]) == ["move", "focus", "kind", "question"]
    assert moves.turn_model(moves.moves_for("v8", "qa"), kinds=True) is v9  # the cache is keyed on the normalised args


def test_v10_turn_validates_with_any_kind():
    turn = _turn10()
    assert not hasattr(turn(move="dig", question="x"), "focus")
    assert turn(move="dig", question="x").kind is None
    assert turn(move="dig", question="x", kind=None).kind is None
    assert turn(move="dig", question="x", kind=" How-It-Works ").kind == "how_it_works"
    assert turn(move="dig", question="x", kind="Own role").kind == "own_role"
    for bad in ("hardship", "", 3, ["steps"]):
        assert turn(move="dig", question="x", kind=bad).kind is None
    assert turn(move="dig", question="x", focus="stray").model_dump().get("focus") is None  # a stray focus is ignored


def test_v10_registered_like_v9():
    assert moves.moves_for("v10", "qa") == moves.moves_for("v7", "qa")
    assert moves.moves_for("v10", "code") == moves.moves_for("v7", "code")
    with pytest.raises(ValueError):
        moves.moves_for("v11", "qa")


@pytest.mark.parametrize("said", ["cho em xin gợi ý", "gợi ý cho em đáp án đi"])
def test_hint_request_refused_in_v10(said):
    d = decide(qa(answer=said), "qa_answer", R10)
    assert isinstance(d, Scripted) and d.reply.text == HINT_REFUSAL_QA + Q0


def test_v10_turn_without_focus_keeps_kind():
    fake = KindFake([{"move": "dig", "kind": "difficulty", "question": GOOD}])
    reply = make_live(fake, R10).next_turn(qa(), "qa_answer")
    assert reply.text == GOOD and reply.log.kind == "difficulty" and reply.log.prompt_version == "v10"
    props = _schema(fake.gen_requests[0])
    assert list(props) == ["move", "kind", "question"]


def test_v10_regeneration_echoes_the_draft_without_focus():
    fake = KindFake([{"move": "dig", "kind": "how_it_works", "question": BAD},
                     {"move": "dig", "kind": "how_it_works", "question": GOOD}])
    reply = make_live(fake, R10).next_turn(qa(), "qa_answer")
    assert reply.text == GOOD and reply.log.kind == "how_it_works" and reply.log.final_source == "llm_regenerated"
    echo = json.loads(fake.gen_requests[1]["messages"][2]["content"])  # the blocked draft, as the model wrote it
    assert list(echo) == ["move", "kind", "question"] and echo["kind"] == "how_it_works"


def test_v10_regeneration_of_a_move_without_kind():
    fake = KindFake([{"move": "challenge", "kind": "steps", "question": BAD},
                     {"move": "challenge", "question": GOOD}])
    reply = make_live(fake, R10).next_turn(qa(), "qa_answer")
    assert reply.text == GOOD and reply.log.kind is None
    assert list(json.loads(fake.gen_requests[1]["messages"][2]["content"])) == ["move", "question"]


def test_context_v10_shows_the_kinds_line():
    ctx = _two_mains_with_kinds()
    out = build_context(ctx, "qa_answer", R10)
    assert f"{KIND_LINE} difficulty, why_chose (gần nhất: why_chose).\n" in out
    assert KIND_LINE not in build_context(ctx, "qa_answer", R7)
