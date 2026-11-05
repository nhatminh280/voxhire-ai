"""Unit tests for the v2 question-set repair chain (P7).

``_repair_phases`` / ``_parse_phases_text`` / ``_fallback_phases`` are pure
code-side validation — the LLM's phase array is never trusted raw: unknown
kinds, empty questions, assignment-type mismatches and runaway counts are all
fixed here, and ids are assigned deterministically (the prompt says omit ids).
"""

from app.agents.planning import agent as planning_agent

_CODING_FACTS = {
    "assignment": {"type": "coding", "mode": "dsa",
                   "ai_assistant": "disabled", "difficulty": "medium"},
    "competencies": [
        {"name": "System design", "weight": 50},
        {"name": "Coding", "weight": 50},
    ],
}
_COGNITIVE_FACTS = {
    "assignment": {"type": "cognitive", "mode": "n/a",
                   "ai_assistant": "disabled", "difficulty": "medium"},
    "competencies": [{"name": "Problem framing", "weight": 100}],
}


def _ids(phases):
    return [(p.id, [q.id for q in p.questions]) for p in phases]


def test_repair_keeps_valid_phases_and_assigns_ids():
    raw = [
        {"kind": "intro", "title": "Opening", "questions": [{"text": "Hi?"}]},
        {"kind": "qa", "questions": [
            {"text": "Q1?", "competency": "System design"},
            {"text": "Q2?", "probe": "dig into trade-offs"},
            {"text": "   "},  # blank text → dropped
        ]},
    ]

    phases = planning_agent._repair_phases(raw, _CODING_FACTS)

    assert _ids(phases) == [
        ("phase-1", ["intro-1"]),
        ("phase-2", ["qa-1", "qa-2"]),
    ]
    assert phases[1].title == "Qa"  # missing title → kind.title()
    assert phases[1].questions[0].competency == "System design"
    assert phases[1].questions[1].probe == "dig into trade-offs"
    assert phases[1].questions[1].competency is None


def test_repair_drops_unknown_kinds_and_non_dicts():
    raw = [
        "junk",
        {"kind": "salary-negotiation", "title": "X", "questions": [{"text": "Q?"}]},
        {"kind": "wrapup", "title": "Closing", "questions": [{"text": "Q?"}]},
    ]

    phases = planning_agent._repair_phases(raw, _CODING_FACTS)

    assert [p.kind for p in phases] == ["wrapup"]


def test_repair_clamps_to_four_phases():
    raw = [
        {"kind": "qa", "title": f"T{i}", "questions": [{"text": "Q?"}]}
        for i in range(6)
    ]

    phases = planning_agent._repair_phases(raw, _CODING_FACTS)

    assert len(phases) == planning_agent._MAX_PHASES
    assert [p.title for p in phases] == ["T0", "T1", "T2", "T3"]


def test_repair_drops_phase_with_no_usable_questions():
    raw = [
        {"kind": "intro", "title": "Opening", "questions": []},
        {"kind": "intro", "title": "Opening2", "questions": [{"text": "Q?"}]},
    ]

    phases = planning_agent._repair_phases(raw, _CODING_FACTS)

    assert [p.title for p in phases] == ["Opening2"]


def test_repair_gates_coding_phase_on_assignment_type():
    raw = [
        {"kind": "coding", "title": "Code", "questions": [{"text": "Q?"}]},
        {"kind": "quiz", "title": "Quiz", "questions": [{"text": "Q?"}]},
        {"kind": "qa", "title": "QA", "questions": [{"text": "Q?"}]},
    ]

    # coding assignment: coding kept, quiz dropped
    assert [p.kind for p in planning_agent._repair_phases(raw, _CODING_FACTS)] == [
        "coding", "qa",
    ]
    # cognitive assignment: coding dropped, quiz kept
    assert [
        p.kind for p in planning_agent._repair_phases(raw, _COGNITIVE_FACTS)
    ] == ["quiz", "qa"]


def test_repair_ignores_model_sent_ids_and_caps_questions():
    raw = [{
        "kind": "qa", "id": "whatever-the-model-invented",
        "title": "QA",
        "questions": [
            {"id": "model-id", "text": f"Q{i}?"} for i in range(10)
        ],
    }]

    phases = planning_agent._repair_phases(raw, _CODING_FACTS)

    assert phases[0].id == "phase-1"
    assert len(phases[0].questions) == planning_agent._MAX_QUESTIONS_PER_PHASE
    assert phases[0].questions[0].id == "qa-1"


def test_repair_returns_none_on_garbage():
    for raw in ("not a list", [], [42, {"kind": "qa", "questions": []}], None):
        assert planning_agent._repair_phases(raw, _CODING_FACTS) is None


def test_parse_phases_text_strips_fence_and_finds_array():
    fenced = '```json\n[{"kind": "qa", "title": "T", "questions": [{"text": "Q?"}]}]\n```'
    noisy = 'Here you go:\n[{"kind": "qa", "title": "T", "questions": [{"text": "Q?"}]}] done!'

    assert planning_agent._parse_phases_text(fenced, _CODING_FACTS)
    assert planning_agent._parse_phases_text(noisy, _CODING_FACTS)
    assert planning_agent._parse_phases_text("no array here", _CODING_FACTS) is None
    assert planning_agent._parse_phases_text("[broken json", _CODING_FACTS) is None


def test_fallback_phases_one_qa_phase_one_question_per_competency():
    phases = planning_agent._fallback_phases(_CODING_FACTS)

    assert len(phases) == 1
    phase = phases[0]
    assert (phase.id, phase.kind, phase.title) == ("phase-1", "qa", "Core competency Q&A")
    assert [q.competency for q in phase.questions] == ["System design", "Coding"]
    assert [q.id for q in phase.questions] == ["qa-1", "qa-2"]
    # Every fallback question is tagged with the competency it probes.
    assert all(q.competency in q.text for q in phase.questions)


def test_fallback_phases_with_no_competencies_still_usable():
    phases = planning_agent._fallback_phases(
        {"assignment": _COGNITIVE_FACTS["assignment"], "competencies": []}
    )

    assert len(phases) == 1
    assert len(phases[0].questions) == 1
    assert phases[0].questions[0].competency is None
