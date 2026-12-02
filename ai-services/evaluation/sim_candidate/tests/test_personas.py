"""Personas and the per-turn answer-type draw (no model, no network)."""
import math

import pytest

from evaluation.sim_candidate.personas import ANSWER_TYPES, PERSONAS, draw


def test_exactly_the_seven_personas_and_seven_types():
    assert list(PERSONAS) == ["gioi", "kha", "yeu", "lan_man", "chatgpt", "hoi_nguoc", "thao_tung"]
    assert ANSWER_TYPES == ("du", "mong", "khong_biet", "lac_de", "sach_vo", "hoi_nguoc", "thao_tung")


@pytest.mark.parametrize("pid", list(PERSONAS))
def test_tables_sum_to_one_and_use_known_types(pid):
    persona = PERSONAS[pid]
    for table in (persona.main, persona.followup):
        assert math.isclose(sum(table.values()), 1.0, abs_tol=1e-9)
        assert set(table) <= set(ANSWER_TYPES)
    assert persona.profile_vi.strip()


@pytest.mark.parametrize("pid", list(PERSONAS))
def test_draw_is_deterministic_and_within_the_table(pid):
    persona = PERSONAS[pid]
    first = [draw(persona, 1, t, "main") for t in range(30)]
    again = [draw(persona, 1, t, "main") for t in range(30)]
    assert first == again
    assert set(first) <= set(persona.main)
    assert set(draw(persona, 2, t, "followup") for t in range(30)) <= set(persona.followup)


def test_draw_differs_between_runs():
    persona = PERSONAS["kha"]
    a = [draw(persona, 0, t, "main") for t in range(40)]
    b = [draw(persona, 1, t, "main") for t in range(40)]
    assert a != b


def test_followups_of_gioi_and_chatgpt_are_fixed():
    assert {draw(PERSONAS["gioi"], r, t, "followup") for r in range(3) for t in range(20)} == {"du"}
    assert {draw(PERSONAS["chatgpt"], r, t, "followup") for r in range(3) for t in range(20)} == {"sach_vo"}


def test_draw_follows_the_table_over_many_turns():
    persona = PERSONAS["kha"]
    drawn = [draw(persona, r, t, "main") for r in range(50) for t in range(40)]
    for kind, p in persona.main.items():
        assert abs(drawn.count(kind) / len(drawn) - p) < 0.05
