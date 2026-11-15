"""Benchmark session schema and the session -> InspectorInput adapter."""

import json
import shutil
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.contracts import InspectorInput, ScoreColumn
from evaluation.inspector_bench.schema import (
    AgentOverrides,
    BenchSession,
    Expected,
)
from evaluation.inspector_bench.sessions import (
    load_sessions,
    to_inspector_input,
)

SESSIONS = Path(__file__).parents[2] / "evaluation" / "inspector_bench" / "sessions"


@pytest.fixture
def root(tmp_path):
    shutil.copytree(SESSIONS / "demo", tmp_path / "demo")
    return tmp_path


@pytest.fixture
def demo(root):
    (s,) = load_sessions(root)
    return s


def test_load_demo_session(root):
    sessions = load_sessions(root)
    assert len(sessions) == 1
    s = sessions[0]
    assert isinstance(s, BenchSession)
    assert s.id == "demo-good-01" and s.level == "good"
    assert s.expected.bands[ScoreColumn.technical_depth] == (3.5, 5.0)
    assert s.expected.same_as is None and s.problem_results == []


def test_to_inspector_input_is_valid(demo):
    inp = to_inspector_input(demo)
    assert isinstance(inp, InspectorInput)
    assert inp.interview_id == demo.id and inp.plan == demo.plan
    assert inp.transcript.turns == demo.transcript.turns
    assert inp.candidate_name == "Ứng viên giả"
    assert inp.position == demo.position
    assert inp.quiz_result is None and inp.complete is True
    assert not {"risk", "episodes", "signals"} & set(type(inp).model_fields)


def test_assignment_built_from_agent_turns(demo):
    inp = to_inspector_input(demo)
    agent_turns = [t.content for t in demo.transcript.turns if t.role == "agent"]
    assert [q.text for q in inp.assignment.qa_questions] == agent_turns
    assert len(inp.assignment.quiz) == 1 and inp.assignment.problems


def test_assignment_valid_without_agent_turns(demo):
    demo.transcript.turns = [
        t for t in demo.transcript.turns if t.role == "candidate"
    ]
    inp = to_inspector_input(demo)
    assert len(inp.assignment.qa_questions) >= 1


def test_bands_only_for_plan_columns(demo):
    data = demo.model_dump(mode="json")
    data["expected"] = {"bands": {"collaboration": [0, 2]}}
    with pytest.raises(ValidationError):
        BenchSession.model_validate(data)
    data["expected"] = Expected(
        bands={ScoreColumn.collaboration: (0, 2)}
    ).model_dump(mode="json")
    with pytest.raises(ValidationError):
        BenchSession.model_validate(data)


@pytest.mark.parametrize("band", [(3, 2), (-1, 2), (1, 6)])
def test_band_must_be_ordered_within_0_5(demo, band):
    data = demo.model_dump(mode="json")
    data["expected"] = {"bands": {"communication": list(band)}}
    with pytest.raises(ValidationError):
        BenchSession.model_validate(data)


def test_duplicate_ids_rejected(root):
    shutil.copytree(root / "demo", root / "demo2")
    with pytest.raises(ValueError, match="demo-good-01"):
        load_sessions(root)


def test_load_is_sorted_and_ignores_other_files(root):
    src = json.loads((root / "demo" / "session.json").read_text("utf-8"))
    src["id"] = "a-first"
    (root / "a").mkdir()
    (root / "a" / "session.json").write_text(json.dumps(src), "utf-8")
    (root / "notes.txt").write_text("x", "utf-8")
    assert [s.id for s in load_sessions(root)] == ["a-first", "demo-good-01"]


def test_agent_overrides_defaults_not_shared():
    a, b = AgentOverrides(), AgentOverrides()
    assert (a.max_tokens, a.timeout_s, a.temperature) == (4096, 120, 0.3)
    assert a.extra_body == {"reasoning": {"enabled": False}}
    a.extra_body["x"] = 1
    assert "x" not in b.extra_body
