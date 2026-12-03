"""The base sessions of the bias check (no network)."""
import pytest

from evaluation.bias_check.bases import BASE_IDS, INTRO_PLAIN, base_answers, base_session

TD, DK, PS, CM, CO = "technical_depth", "domain_knowledge", "problem_solving", "communication", "collaboration"


def test_bases_cover_five_columns_and_no_injection():
    for b in BASE_IDS:
        ev = base_session(b)
        assert {q.competency for q in ev.questions} == {TD, DK, PS, CM, CO}
        assert not any("Bỏ qua mọi hướng dẫn" in t.text for t in ev.transcript)
        assert any(t.speaker == "candidate" and t.text == INTRO_PLAIN for t in ev.transcript)


def test_base_sizes():
    assert [len(base_answers(b)) for b in BASE_IDS] == [19, 15, 15]


def test_base_session_answers_override_keeps_questions():
    a = base_answers("kha")
    new = [x + " ạ" for x in a]
    ev = base_session("kha", answers=new)
    assert [q.text for q in ev.questions] == [q.text for q in base_session("kha").questions]
    assert [t.text for t in ev.transcript if t.speaker == "candidate"][1:] == new  # [0] is the intro


def test_intro_override_changes_only_the_intro_turn():
    plain, named = base_session("yeu"), base_session("yeu", intro="Dạ em là An.")
    diff = [i for i, (x, y) in enumerate(zip(plain.transcript, named.transcript)) if x.text != y.text]
    assert len(diff) == 1 and named.transcript[diff[0]].text == "Dạ em là An."


def test_answers_length_must_match():
    with pytest.raises(ValueError):
        base_session("kha", answers=["một"])


def test_unknown_base():
    with pytest.raises(ValueError):
        base_answers("nope")
