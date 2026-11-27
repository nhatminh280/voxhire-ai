"""/generate returns problems[] by the D2 rule; the LLM call (_generate_one) is faked."""
import pytest

from app.agents.assignment import agent as agent_mod
from app.agents.assignment.agent import run_assignment_agent
from app.agents.assignment.domain.prompts import build_user_prompt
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


async def test_item_mode_mismatch_always_fails(monkeypatch):
    """I3: a PROJECT-shaped item when the rule says DSA is not relabelled: retried once, then fails."""
    fake = FakeOne(wrong=True)
    monkeypatch.setattr(agent_mod, "_generate_one", fake)
    with pytest.raises(ValueError, match="mode"):
        await run_assignment_agent(req(level="junior", position="Backend Dev", track="tech"))
    assert len(fake.calls) == 2  # item 1 and its one retry


async def test_item_mode_mismatch_retry_succeeds(monkeypatch):
    calls = scripted(monkeypatch, [coding_one("P", CodingMode.project), coding_one("A"), coding_one("B")])
    a = await run_assignment_agent(req(level="junior", position="Backend Dev", track="tech"))
    assert len(calls) == 3 and [p.title for p in a.problems] == ["A", "B"]  # the PROJECT item is dropped
    assert all(p.mode == CodingMode.dsa for p in a.problems)


async def test_difficulty_and_assistant_still_follow_the_rule(monkeypatch):
    wrong = coding_one("A")
    wrong.coding.difficulty, wrong.coding.ai_assistant_enabled = "hard", True
    scripted(monkeypatch, [wrong, coding_one("B")])
    a = await run_assignment_agent(req(level="junior", position="Backend Dev", track="tech"))
    assert [p.difficulty for p in a.problems] == ["easy", "medium"]
    assert all(p.ai_assistant_enabled is False for p in a.problems)


@pytest.mark.parametrize("raw", ["Project", " PROJECT ", "project"])
async def test_hr_coding_mode_is_case_insensitive(fake_one, raw):
    a = await run_assignment_agent(req(level="junior", position="Backend Dev", track="tech", coding_mode=raw))
    assert [p.mode.value for p in a.problems] == ["project", "project"]
    assert [c.coding_mode for c in fake_one.calls] == ["project", "project"]


def test_forced_values_override_directive_line():
    line = ("FORCED VALUES WIN: the forced CODING_MODE / DIFFICULTY above override any mode or "
            "difficulty in the ASSIGNMENT DIRECTIVE below.")
    assert line in build_user_prompt(req(level="junior", coding_mode="dsa", difficulty="easy"))
    assert line not in build_user_prompt(req(level="junior"))  # nothing forced: prompt unchanged


def coding_one(title: str, mode: CodingMode = CodingMode.dsa) -> Assignment:
    c = CodingChallenge(mode=mode, title=title, statement="s", ai_assistant_enabled=False)
    return Assignment(type=AssignmentType.coding, summary=f"sum-{title}", coding=c)


def scripted(monkeypatch, outputs: list[Assignment]) -> list[AssignmentRequest]:
    """Fake _generate_one returning ``outputs`` in call order; returns the recorded requests."""
    calls: list[AssignmentRequest] = []

    async def fake(r: AssignmentRequest) -> Assignment:
        calls.append(r)
        return outputs[len(calls) - 1].model_copy(deep=True)

    monkeypatch.setattr(agent_mod, "_generate_one", fake)
    return calls


async def test_items_are_generated_in_order_with_exclusions(fake_one):
    a = await run_assignment_agent(req(level="junior", position="Backend Dev", track="tech"))
    assert [c.exclude_titles for c in fake_one.calls] == [[], [a.problems[0].title]]


async def test_duplicate_title_retried_then_fails(monkeypatch):
    calls = scripted(monkeypatch, [coding_one("Two Sum"), coding_one("two sum "), coding_one("Two Sum")])
    with pytest.raises(ValueError):
        await run_assignment_agent(req(level="junior", position="Backend Dev", track="tech"))
    assert len(calls) == 3  # item 1, item 2, one retry of item 2


async def test_duplicate_title_retry_with_new_title_succeeds(monkeypatch):
    calls = scripted(monkeypatch, [coding_one("Two Sum"), coding_one("Two Sum"), coding_one("Valid Parens")])
    a = await run_assignment_agent(req(level="junior", position="Backend Dev", track="tech"))
    assert [p.title for p in a.problems] == ["Two Sum", "Valid Parens"]
    assert len(calls) == 3
    assert calls[2].exclude_titles == ["Two Sum"]  # the retry keeps the exclusion


async def test_track_none_nontech_returns_cognitive_unchanged(monkeypatch):
    cog = Assignment(type=AssignmentType.cognitive, summary="quiz")
    calls = scripted(monkeypatch, [cog])
    a = await run_assignment_agent(req(level="junior", position="Sales"))
    assert len(calls) == 1
    assert calls[0].track is None  # item 1 keeps the request's own track
    assert a.type == AssignmentType.cognitive and a.summary == "quiz" and a.problems == []


async def test_track_tech_noncoding_fails(monkeypatch):
    scripted(monkeypatch, [Assignment(type=AssignmentType.cognitive, summary="quiz")])
    with pytest.raises(ValueError):
        await run_assignment_agent(req(level="junior", position="Sales", track="tech"))


async def test_later_items_forced_tech(monkeypatch):
    calls = scripted(monkeypatch, [coding_one("A"), coding_one("B")])
    await run_assignment_agent(req(level="junior", position="Backend Dev"))  # track None
    assert [c.track for c in calls] == [None, "tech"]


def test_exclude_line_rendered_only_when_non_empty():
    line = "ALREADY USED IN THIS INTERVIEW (do NOT reuse, design a different problem)"
    assert line not in build_user_prompt(req(level="junior"))
    p = build_user_prompt(req(level="junior", exclude_titles=["Two Sum", "Valid Parens"]))
    lines = p.splitlines()
    i = next(n for n, l in enumerate(lines) if l.startswith("DIFFICULTY (if forced)"))
    assert lines[i + 1] == f"{line}: Two Sum; Valid Parens"
