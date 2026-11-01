"""/generate returns problems[] by the D2 rule; the LLM call (_generate_one) is faked."""
import pytest

from app.agents.assignment import agent as agent_mod
from app.agents.assignment.agent import run_assignment_agent
from app.schemas.assignment import (
    Assignment, AssignmentRequest, AssignmentType, CodingChallenge, CodingMode,
)


def req(**kw) -> AssignmentRequest:
    return AssignmentRequest(interview_id="iv-1", **kw)


class FakeOne:
    """Stands in for _generate_one: records each request, returns a coding Assignment.

    ``wrong`` makes the model ignore the forced mode/difficulty (to test the overwrite);
    ``fail_on`` raises on that 0-based call index."""

    def __init__(self, wrong: bool = False, fail_on: int | None = None):
        self.calls: list[AssignmentRequest] = []
        self.wrong = wrong
        self.fail_on = fail_on

    async def __call__(self, r: AssignmentRequest) -> Assignment:
        i = len(self.calls)
        self.calls.append(r)
        if self.fail_on == i:
            raise ValueError("boom")
        if r.track == "nontech":
            return Assignment(type=AssignmentType.cognitive, summary="quiz")
        mode = CodingMode(r.coding_mode) if r.coding_mode else CodingMode.dsa
        if self.wrong:
            mode = CodingMode.project if mode == CodingMode.dsa else CodingMode.dsa
        coding = CodingChallenge(
            mode=mode, title=f"item-{i}", difficulty="hard" if self.wrong else (r.difficulty or "medium"),
            statement="s", ai_assistant_enabled=self.wrong ^ (mode == CodingMode.project),
        )
        return Assignment(type=AssignmentType.coding, summary=f"summary-{i}", coding=coding)


@pytest.fixture
def fake_one(monkeypatch) -> FakeOne:
    fake = FakeOne()
    monkeypatch.setattr(agent_mod, "_generate_one", fake)
    return fake


async def test_junior_backend_gets_two_dsa_items(fake_one):
    a = await run_assignment_agent(req(level="junior", position="Backend Dev", track="tech"))
    assert [p.difficulty for p in a.problems] == ["easy", "medium"]
    assert all(p.mode.value == "dsa" and not p.ai_assistant_enabled for p in a.problems)
    assert a.coding == a.problems[0]
    assert [c.coding_mode for c in fake_one.calls] == ["dsa", "dsa"]  # forced mode + difficulty per call
    assert [c.difficulty for c in fake_one.calls] == ["easy", "medium"]


async def test_mid_frontend_gets_one_project(fake_one):
    a = await run_assignment_agent(req(level="mid", position="Frontend Engineer", track="tech"))
    assert len(a.problems) == 1
    p = a.problems[0]
    assert p.mode.value == "project" and p.ai_assistant_enabled is True and p.difficulty == "medium"
    assert a.coding == p
    assert [c.coding_mode for c in fake_one.calls] == ["project"]


async def test_hr_coding_mode_is_honoured(fake_one):
    a = await run_assignment_agent(
        req(level="mid", position="Frontend Engineer", track="tech", coding_mode="dsa")
    )
    assert [p.mode.value for p in a.problems] == ["dsa"]
    assert a.problems[0].ai_assistant_enabled is False
    assert [c.coding_mode for c in fake_one.calls] == ["dsa"]


async def test_no_level_keeps_old_behaviour(fake_one):
    r = req(position="Backend Dev", track="tech", coding_mode="project")
    a = await run_assignment_agent(r)
    assert len(fake_one.calls) == 1
    assert fake_one.calls[0] == r  # request passed through untouched
    assert a.coding is not None and a.problems == [a.coding]


async def test_manager_level_keeps_old_behaviour(fake_one):
    # manager has no level defaults -> same as no level
    a = await run_assignment_agent(req(level="manager", position="Eng Manager", track="tech"))
    assert len(fake_one.calls) == 1
    assert a.problems == [a.coding]


async def test_level_is_case_insensitive(fake_one):
    a = await run_assignment_agent(req(level=" Senior ", position="Backend Dev", track="tech"))
    assert [p.difficulty for p in a.problems] == ["hard"]


async def test_nontech_keeps_cognitive(fake_one):
    a = await run_assignment_agent(req(level="junior", position="Sales", track="nontech"))
    assert len(fake_one.calls) == 1
    assert a.type == AssignmentType.cognitive
    assert a.problems == []


async def test_one_failed_item_fails_generate(monkeypatch):
    monkeypatch.setattr(agent_mod, "_generate_one", FakeOne(fail_on=1))
    with pytest.raises(ValueError):
        await run_assignment_agent(req(level="junior", position="Backend Dev", track="tech"))


async def test_item_without_coding_fails_generate(monkeypatch):
    async def cognitive(r):
        return Assignment(type=AssignmentType.cognitive, summary="x")

    monkeypatch.setattr(agent_mod, "_generate_one", cognitive)
    with pytest.raises(ValueError):
        await run_assignment_agent(req(level="junior", position="Backend Dev", track="tech"))


async def test_item_mode_mismatch_is_corrected(monkeypatch):
    monkeypatch.setattr(agent_mod, "_generate_one", FakeOne(wrong=True))
    a = await run_assignment_agent(req(level="junior", position="Backend Dev", track="tech"))
    assert [p.difficulty for p in a.problems] == ["easy", "medium"]
    assert all(p.mode.value == "dsa" and p.ai_assistant_enabled is False for p in a.problems)
    assert a.coding == a.problems[0]
