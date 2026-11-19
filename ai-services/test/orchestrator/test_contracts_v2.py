"""v2 session-create body (spec hop-dong-api-v2.md, 3.1 and 4.1)."""

import copy

import pytest
from pydantic import ValidationError

from app.contracts import (
    FollowUp,
    InterviewContext,
    QaQuestion,
    ScoreColumn,
    SessionCreate,
    SessionMode,
    SessionType,
    VALID_KINDS,
    session_body_hash,
)

BASE = {
    "session_id": "5b0c-e1",
    "application_id": "a77f-02",
    "session_type": "screening",
    "mode": "ai",
    "language": "vi",
    "scheduled_at": 1794600000.0,
    "duration_minutes": 25,
    "candidate": {"name": "Nguyễn Văn An", "cv_text": "CV"},
    "job": {"position": "Backend Intern", "level": "junior", "jd_text": "JD"},
    "screening": {
        "questions": [
            {
                "id": "q1",
                "text": "Bạn kể về một lần xử lý sự cố production?",
                "competency": "problem_solving",
                "probe": "Muốn biết ứng viên tự tìm nguyên nhân gốc",
                "required": True,
                "follow_up": {"enabled": True, "max": 2},
            }
        ],
        "weights": {"problem_solving": 2, "communication": 1},
        "closing": {"minutes": 5, "facts": ["Công ty làm việc hybrid 3 ngày/tuần"]},
    },
}

QUESTION = BASE["screening"]["questions"][0]

QUIZ_ITEM = {
    "id": "qz-1",
    "version": 3,
    "skill": "sql",
    "prompt": "p",
    "options": ["a", "b", "c", "d"],
    "answer": "B",
}
PROBLEM = {
    "id": "p-1",
    "version": 2,
    "title": "t",
    "statement": "s",
    "minutes": 20,
    "languages": ["python", "javascript"],
}
OA_BODY = {
    "bank_version": "2026.11.1",
    "quiz": {"minutes": 10, "items": [QUIZ_ITEM]},
    "coding": {"problems": [PROBLEM]},
}
HUMAN_BODY = {
    "start_section": "qa",
    "questions": [
        {"id": "q1", "text": "t", "competency": "technical_depth", "probe": "p"}
    ],
    "weights": {"technical_depth": 1},
    "problems": [{"id": "p-1", "version": 2, "title": "t", "statement": "s"}],
}


def make(**changes):
    body = copy.deepcopy(BASE)
    body.update(copy.deepcopy(changes))
    return body


def screening(**changes):
    """BASE with `screening` fields replaced (a key set to None is removed)."""
    block = copy.deepcopy(BASE["screening"])
    for key, value in changes.items():
        if value is None:
            block.pop(key, None)
        else:
            block[key] = value
    return make(screening=block)


def quan_sat(**changes):
    """Screening/quan_sat body: no `closing` (it is only valid in `ai`)."""
    block = copy.deepcopy(BASE["screening"])
    block.pop("closing")
    block.update(changes)
    return make(mode="quan_sat", screening=block)


def test_valid_screening_ai_body():
    spec = SessionCreate(**make(hr_notes="Ưu tiên hỏi kỹ về SQL"))
    assert spec.session_type == SessionType.screening and spec.mode == SessionMode.ai
    assert spec.screening.questions[0].follow_up == FollowUp(enabled=True, max=2)
    assert spec.screening.questions[0].competency == ScoreColumn.problem_solving
    assert spec.screening.closing.minutes == 5
    assert spec.hr_notes == "Ưu tiên hỏi kỹ về SQL"


def test_valid_kinds_are_the_four_combinations_of_3_1():
    assert VALID_KINDS == {
        (SessionType.oa, None),
        (SessionType.screening, SessionMode.ai),
        (SessionType.screening, SessionMode.quan_sat),
        (SessionType.human, SessionMode.quan_sat),
    }


def test_valid_oa_and_human_bodies():
    oa = SessionCreate(**make(session_type="oa", mode=None, screening=None, oa=OA_BODY))
    assert oa.oa.quiz.items[0].answer == "B"
    assert oa.oa.coding.problems[0].languages == ["python", "javascript"]
    human = SessionCreate(
        **make(
            session_type="human",
            mode="quan_sat",
            duration_minutes=60,
            screening=None,
            human=HUMAN_BODY,
        )
    )
    assert human.human.start_section == "qa"
    assert human.human.problems[0].id == "p-1"


@pytest.mark.parametrize(
    "kind", [("oa", "ai"), ("screening", None), ("human", "ai"), ("oa", "quan_sat")]
)
def test_invalid_kind_is_rejected(kind):
    session_type, mode = kind
    blocks = {"oa": OA_BODY, "screening": BASE["screening"], "human": HUMAN_BODY}
    body = make(session_type=session_type, mode=mode, screening=None)
    body[session_type] = blocks[session_type]
    with pytest.raises(ValidationError):
        SessionCreate(**body)


def test_block_must_match_session_type():
    with pytest.raises(ValidationError):  # screening + oa block only
        SessionCreate(**make(screening=None, oa=OA_BODY))
    with pytest.raises(ValidationError):  # no block at all
        SessionCreate(**make(screening=None))
    with pytest.raises(ValidationError):  # two blocks
        SessionCreate(**make(oa=OA_BODY))
    with pytest.raises(ValidationError):  # human block on a screening body
        SessionCreate(**make(screening=None, human=HUMAN_BODY))


@pytest.mark.parametrize(
    "mode,minutes,ok",
    [
        ("ai", 30, True),
        ("ai", 31, False),
        ("ai", 0, False),
        ("quan_sat", 120, True),
        ("quan_sat", 121, False),
        ("quan_sat", None, False),
    ],
)
def test_duration_limits(mode, minutes, ok):
    body = make() if mode == "ai" else quan_sat()
    body["duration_minutes"] = minutes
    if ok:
        assert SessionCreate(**body).duration_minutes == minutes
    else:
        with pytest.raises(ValidationError):
            SessionCreate(**body)


def test_ai_without_duration_is_rejected_and_oa_ignores_it():
    body = make()
    body.pop("duration_minutes")
    with pytest.raises(ValidationError):
        SessionCreate(**body)
    oa = make(session_type="oa", mode=None, screening=None, oa=OA_BODY)
    oa.pop("duration_minutes")
    assert SessionCreate(**oa).duration_minutes is None


def test_question_limits():
    many = [{**QUESTION, "id": f"q{i}"} for i in range(40)]
    assert len(SessionCreate(**screening(questions=many)).screening.questions) == 40
    with pytest.raises(ValidationError):  # 41 questions
        SessionCreate(**screening(questions=many + [{**QUESTION, "id": "q40"}]))
    assert SessionCreate(**screening(questions=[{**QUESTION, "id": "x" * 64}]))
    with pytest.raises(ValidationError):  # id of 65 chars
        SessionCreate(**screening(questions=[{**QUESTION, "id": "x" * 65}]))
    with pytest.raises(ValidationError):  # follow_up.max 4
        SessionCreate(
            **screening(questions=[{**QUESTION, "follow_up": {"enabled": True, "max": 4}}])
        )
    assert SessionCreate(
        **screening(questions=[{**QUESTION, "follow_up": {"enabled": False, "max": 3}}])
    )
    with pytest.raises(ValidationError):  # unknown competency
        SessionCreate(**screening(questions=[{**QUESTION, "competency": "luck"}]))


def test_weights_must_be_positive_and_known():
    with pytest.raises(ValidationError):
        SessionCreate(**screening(weights={"communication": 0}))
    with pytest.raises(ValidationError):
        SessionCreate(**screening(weights={"communication": 101}))
    with pytest.raises(ValidationError):
        SessionCreate(**screening(weights={"luck": 1}))
    assert SessionCreate(**screening(weights=None)).screening.weights is None


def test_hr_notes_limit():
    assert len(SessionCreate(**make(hr_notes="x" * 2000)).hr_notes) == 2000
    with pytest.raises(ValidationError):
        SessionCreate(**make(hr_notes="x" * 2001))


def test_closing_only_in_ai():
    assert SessionCreate(**make()).screening.closing is not None
    body = quan_sat(closing={"minutes": 5, "facts": []})
    with pytest.raises(ValidationError):
        SessionCreate(**body)
    assert SessionCreate(**quan_sat()).screening.closing is None


def test_oa_needs_quiz_or_coding():
    def oa(**block):
        return make(session_type="oa", mode=None, screening=None, oa=block)

    quiz = OA_BODY["quiz"]
    coding = OA_BODY["coding"]
    assert SessionCreate(**oa(bank_version="v", quiz=quiz)).oa.coding is None
    assert SessionCreate(**oa(bank_version="v", coding=coding)).oa.quiz is None
    with pytest.raises(ValidationError):  # neither
        SessionCreate(**oa(bank_version="v"))
    items = [{**QUIZ_ITEM, "id": f"qz{i}"} for i in range(21)]
    with pytest.raises(ValidationError):  # 21 quiz items
        SessionCreate(**oa(bank_version="v", quiz={"minutes": 10, "items": items}))
    assert SessionCreate(
        **oa(bank_version="v", quiz={"minutes": 10, "items": items[:20]})
    )
    problems = [{**PROBLEM, "id": f"p{i}"} for i in range(6)]
    with pytest.raises(ValidationError):  # 6 problems
        SessionCreate(**oa(bank_version="v", coding={"problems": problems}))
    assert SessionCreate(**oa(bank_version="v", coding={"problems": problems[:5]}))
    three = {**QUIZ_ITEM, "options": ["a", "b", "c"]}
    with pytest.raises(ValidationError):  # 3 options
        SessionCreate(**oa(bank_version="v", quiz={"minutes": 10, "items": [three]}))
    with pytest.raises(ValidationError):  # answer outside A-D
        SessionCreate(
            **oa(
                bank_version="v",
                quiz={"minutes": 10, "items": [{**QUIZ_ITEM, "answer": "E"}]},
            )
        )
    with pytest.raises(ValidationError):  # no language
        SessionCreate(
            **oa(
                bank_version="v",
                coding={"problems": [{**PROBLEM, "languages": []}]},
            )
        )


def test_screening_ai_needs_one_question():
    with pytest.raises(ValidationError):
        SessionCreate(**screening(questions=[]))
    assert SessionCreate(**quan_sat(questions=[])).screening.questions == []


def test_scheduled_at_in_milliseconds_is_rejected():
    with pytest.raises(ValidationError):
        SessionCreate(**make(scheduled_at=1794600000000.0))
    assert SessionCreate(**make(scheduled_at=1794600000.0)).scheduled_at == 1794600000.0


@pytest.mark.parametrize("bad", ["../x", "", "a/b", "-x", "x" * 129])
def test_unsafe_session_id_is_rejected(bad):
    with pytest.raises(ValidationError):
        SessionCreate(**make(session_id=bad))
    with pytest.raises(ValidationError):
        SessionCreate(**make(application_id=bad))


def test_job_level_rejects_manager():
    for level in ("intern", "junior", "mid", "senior"):
        body = make(job={"position": "p", "level": level, "jd_text": "JD"})
        assert SessionCreate(**body).job.level == level
    with pytest.raises(ValidationError):
        SessionCreate(**make(job={"position": "p", "level": "manager", "jd_text": "JD"}))


def test_language_and_text_limits():
    with pytest.raises(ValidationError):
        SessionCreate(**make(language="fr"))
    with pytest.raises(ValidationError):
        SessionCreate(**make(job={"position": "p", "level": "mid", "jd_text": ""}))
    with pytest.raises(ValidationError):
        SessionCreate(**make(candidate={"name": ""}))
    assert SessionCreate(**make(candidate={"name": "A"})).candidate.cv_text == ""


def test_qa_question_and_context_extras_default_to_none():
    question = QaQuestion(skill="s", text="t")
    assert question.question_id is None and question.follow_up_max is None
    assert QaQuestion(skill="s", text="t", follow_up_max=3).follow_up_max == 3
    with pytest.raises(ValidationError):
        QaQuestion(skill="s", text="t", follow_up_max=4)
    with pytest.raises(ValidationError):
        QaQuestion(skill="s", text="t", follow_up_max=-1)
    fields = InterviewContext.model_fields
    assert fields["spec"].default is None and fields["create_hash"].default is None


def test_pass_threshold_defaults_to_3_and_is_kept():
    assert SessionCreate(**BASE).pass_threshold == 3.0
    assert SessionCreate(**{**BASE, "pass_threshold": 4.5}).pass_threshold == 4.5
    assert SessionCreate(**{**BASE, "pass_threshold": 0}).pass_threshold == 0
    assert SessionCreate(**{**BASE, "pass_threshold": 5}).pass_threshold == 5


@pytest.mark.parametrize("bad", [-0.1, 5.1, 100, "cao"])
def test_pass_threshold_out_of_range_is_rejected(bad):
    with pytest.raises(ValidationError):
        SessionCreate(**{**BASE, "pass_threshold": bad})


def test_hash_ignores_key_order_and_defaults():
    base = {k: v for k, v in BASE.items() if k != "hr_notes"}
    a = session_body_hash(SessionCreate(**base))
    b = session_body_hash(SessionCreate(**dict(reversed(list(base.items())))))
    c = session_body_hash(SessionCreate(**{**base, "hr_notes": ""}))  # default written out
    assert a == b == c and len(a) == 64
    assert session_body_hash(SessionCreate(**{**base, "hr_notes": "khác"})) != a


def test_duplicate_question_ids_are_rejected():
    q = BASE["screening"]["questions"][0]
    with pytest.raises(ValidationError, match="question ids must be unique"):
        SessionCreate(**screening(questions=[{**q, "id": "q1"}, {**q, "id": "q1"}]))
    first = HUMAN_BODY["questions"][0]
    human = {**HUMAN_BODY, "questions": [first, {**first, "text": "u"}]}
    with pytest.raises(ValidationError, match="question ids must be unique"):
        SessionCreate(**make(session_type="human", mode="quan_sat", duration_minutes=60, screening=None, human=human))


def test_human_start_coding_needs_a_problem():
    human = {**HUMAN_BODY, "start_section": "coding", "problems": []}
    body = make(session_type="human", mode="quan_sat", duration_minutes=60, screening=None, human=human)
    with pytest.raises(ValidationError):
        SessionCreate(**body)
    ok = {**human, "problems": HUMAN_BODY["problems"]}
    assert SessionCreate(**{**body, "human": ok}).human.start_section == "coding"


def test_safe_errors_never_returns_a_client_dict_key():
    from app.contracts import CodeSnapshot
    from app.orchestrator.api.errors import safe_errors

    both = screening(weights={"KHOA-BI-MAT": "abc"})
    with pytest.raises(ValidationError) as exc:
        SessionCreate(**both)
    errors = safe_errors(exc.value, SessionCreate)
    assert "KHOA-BI-MAT" not in repr(errors)
    assert errors == [
        {"loc": ["screening", "weights", "[key]"], "type": "enum"},
        {"loc": ["screening", "weights", "[key]"], "type": "float_parsing"},
    ]
    with pytest.raises(ValidationError) as exc:
        SessionCreate(**screening(weights={"problem_solving": "abc"}))
    assert safe_errors(exc.value, SessionCreate) == [{"loc": ["screening", "weights", "[key]"], "type": "float_parsing"}]
    with pytest.raises(ValidationError) as exc:
        CodeSnapshot(ts=1, files={"SECRET/path.py": 5})
    assert safe_errors(exc.value, CodeSnapshot) == [{"loc": ["files", "[key]"], "type": "string_type"}]
    # without a root nothing the client could have chosen survives (only FastAPI's own first part does)
    assert safe_errors(exc.value) == [{"loc": ["[key]", "[key]"], "type": "string_type"}]


def test_pass_threshold_is_rounded_to_two_decimals_so_the_shown_one_is_the_compared_one():
    assert SessionCreate(**{**BASE, "pass_threshold": 3.333}).pass_threshold == 3.33
    assert SessionCreate(**{**BASE, "pass_threshold": 3.999}).pass_threshold == 4.0
    assert SessionCreate(**{**BASE, "pass_threshold": 3.75}).pass_threshold == 3.75
