"""Context builder: the live InterviewContext rendered in the benchmark case layout (Task 5)."""

from app.contracts import (
    AgentTurn,
    CandidateLeft,
    CandidateRejoined,
    CandidateSpoke,
    CodeRun,
    CodeSnapshot,
    CodingProblem,
    Difficulty,
    GuardResult,
    PartSubmitted,
    QaQuestion,
    QuestionDraft,
    QuestionSource,
    SkillEvidence,
    TestFailure,
)
from app.agents.interview_core.context import build_context
from app.agents.interview_core.lines import UNCLEAR
from app.orchestrator.config import InterviewRules
from test.orchestrator.factories import S, T0, apply, at_state

RULES = InterviewRules()
QA0 = T0 + 121  # first Q&A turn


def _main(ts, text, idx, trigger="qa_answer"):
    log = QuestionDraft(source=QuestionSource.prewritten, guard=GuardResult.not_applicable,
                        main_index=idx, final_source="prewritten")
    return AgentTurn(ts=ts, trigger=trigger, text=text, log=log)


def _gen(ts, text, move="clarify", trigger="qa_answer"):
    log = QuestionDraft(source=QuestionSource.generated, guard=GuardResult.passed, move=move)
    return AgentTurn(ts=ts, trigger=trigger, text=text, log=log)


def _qa_base():
    """In Q&A with three planned questions (python, sql, git) and a CV."""
    ctx = at_state(S.in_qa)
    assignment = ctx.assignment.model_copy(update={"qa_questions": [
        QaQuestion(skill="Python", text="Trong Python, tìm một phần tử trong list và trong dict khác nhau thế nào?"),
        QaQuestion(skill="SQL", text="Một câu truy vấn chạy chậm, bạn sẽ làm gì để nó nhanh hơn?"),
        QaQuestion(skill="Git", text="Bạn xử lý xung đột khi merge thế nào?"),
    ]})
    request = ctx.request.model_copy(update={"cv": 'SV năm 3 CNTT; đồ án nhóm "quản lý thư viện" (Flask + MySQL).'})
    return ctx.model_copy(update={"assignment": assignment, "request": request})


def _at(ctx, now, left):
    return ctx.model_copy(update={"turn_requested_at": now, "deadline": now + left})


def _q02():
    ctx = apply(
        _qa_base(),
        _main(QA0, "Trong Python, tìm một phần tử trong list và trong dict khác nhau thế nào?", 0, "qa_start"),
        CandidateSpoke(ts=QA0 + 20, text="dạ list thì duyệt từ đầu, còn dict dùng hash nên tra rất nhanh ạ."),
        _main(QA0 + 30, "Một câu truy vấn chạy chậm, bạn sẽ làm gì để nó nhanh hơn?", 1),
        CandidateSpoke(ts=QA0 + 50, text="dạ... em thêm index ạ."),
    )
    return _at(ctx, QA0 + 51, 170)


def test_qa_context_matches_q02_layout():
    ctx = _q02()
    before = ctx.model_dump()
    expected = (
        "- **Vị trí:** Backend Intern. JD: sql, docker.\n"
        '- **CV:** SV năm 3 CNTT; đồ án nhóm "quản lý thư viện" (Flask + MySQL).\n'
        '- **Kế hoạch:** ✓ K1 Python · ▶ **K2 SQL** — câu chính: "Một câu truy vấn chạy chậm, '
        'bạn sẽ làm gì để nó nhanh hơn?" · ○ K3 Git.\n'
        "- **Trạng thái:** hỏi tiếp K2: 0/2 · còn 2'50\".\n"
        "\n"
        "**Lượt thoại**\n"
        "1. **Agent:** Trong Python, tìm một phần tử trong list và trong dict khác nhau thế nào?\n"
        "2. **ƯV:** dạ list thì duyệt từ đầu, còn dict dùng hash nên tra rất nhanh ạ.\n"
        "3. **Agent:** Một câu truy vấn chạy chậm, bạn sẽ làm gì để nó nhanh hơn?\n"
        "4. **ƯV:** dạ... em thêm index ạ.\n"
    )
    assert build_context(ctx, "qa_answer", RULES) == expected
    assert ctx.model_dump() == before  # pure: the input is untouched


def test_cv_uses_matching_skill_evidence():
    ctx = _q02()
    plan = ctx.plan.model_copy(update={"skill_evidence": [
        SkillEvidence(name="sql", evidence="truy vấn MySQL cho đồ án"),
        SkillEvidence(name="SQL", evidence="có dùng EXPLAIN"),
        SkillEvidence(name="python", evidence="Flask"),
    ]})
    out = build_context(ctx.model_copy(update={"plan": plan}), "qa_answer", RULES)
    assert "- **CV:** truy vấn MySQL cho đồ án; có dùng EXPLAIN\n" in out
    no_cv = ctx.model_copy(update={"request": ctx.request.model_copy(update={"cv": ""})})
    assert "**CV:**" not in build_context(no_cv, "qa_answer", RULES)


def test_followup_labels_and_counter():
    ctx = apply(
        _q02(),
        _gen(QA0 + 60, "Em chọn cột nào để thêm index?"),
        CandidateSpoke(ts=QA0 + 80, text="dạ cột tên ạ."),
    )
    out = build_context(_at(ctx, QA0 + 81, 140), "qa_answer", RULES)
    assert "4. **ƯV:** dạ... em thêm index ạ.\n5. **Agent (hỏi tiếp 1):** Em chọn cột nào để thêm index?\n" in out
    assert "- **Trạng thái:** hỏi tiếp K2: 1/2 · còn 2'20\"." in out
    assert "nhắc im lặng" not in out


def test_status_shows_per_question_limit():
    ctx = _q02()
    qa = list(ctx.assignment.qa_questions)
    qa[1] = qa[1].model_copy(update={"follow_up_max": 3})
    ctx = ctx.model_copy(update={"assignment": ctx.assignment.model_copy(update={"qa_questions": qa})})
    out = build_context(ctx, "qa_answer", RULES)
    assert "hỏi tiếp K2: 0/3" in out and "0/2" not in out


def test_reask_after_rejoin_is_not_a_followup():
    q = "Trong Python, tìm một phần tử trong list và trong dict khác nhau thế nào?"
    ctx = apply(_qa_base(), _main(QA0, q, 0, "qa_start"), CandidateLeft(ts=QA0 + 5),
                CandidateRejoined(ts=QA0 + 30), CandidateSpoke(ts=QA0 + 40, text="Dừng lại đi"))
    out = build_context(_at(ctx, QA0 + 41, 400), "qa_answer", RULES)
    assert f"1. **Agent:** {q}\n2. **Agent (nhắc lại):** {q}\n3. **ƯV:** Dừng lại đi\n" in out
    assert "- **Trạng thái:** hỏi tiếp K1: 0/2" in out and "hỏi tiếp 1" not in out


def test_side_lines_are_not_numbered():
    ctx = apply(
        _q02(),
        AgentTurn(ts=QA0 + 60, trigger="qa_answer", text=UNCLEAR,
                  log=QuestionDraft(source=QuestionSource.fixed, guard=GuardResult.not_applicable,
                                    move="unclear", final_source="fixed")),
        CandidateSpoke(ts=QA0 + 70, text="cột tên ạ."),
        _gen(QA0 + 80, "Em chọn cột nào?"),
    )
    out = build_context(_at(ctx, QA0 + 81, 140), "qa_answer", RULES)
    assert "**Agent:** Mình nghe chưa rõ" in out and "**Agent (hỏi tiếp 1):** Em chọn cột nào?" in out
    assert "hỏi tiếp K2: 1/2" in out


def test_silence_shows_nudge_counter():
    ctx = apply(
        _q02(),
        _gen(QA0 + 60, "Bạn cứ nghĩ thành tiếng nhé.", move="nudge", trigger="qa_silence"),
    )
    out = build_context(_at(ctx, QA0 + 61, 240), "qa_silence", RULES)
    assert "- **Trạng thái:** hỏi tiếp K2: 1/2 · nhắc im lặng đã dùng: 1/1 · còn 4'." in out
    quiet = apply(_qa_base(), _main(QA0, "Khi nào dùng Pinia thay vì props?", 0, "qa_start"))
    fresh = build_context(_at(quiet, QA0 + 20, 240), "qa_silence", RULES)
    assert "nhắc im lặng đã dùng: 0/1" in fresh
    assert fresh.rstrip().endswith("2. *[im lặng 20 giây]*")
    # redirect counter shows only once used; last question flag adds the marker
    red = apply(_q02(), _gen(QA0 + 60, "Quay lại nhé.", move="redirect"))
    red = _at(red, QA0 + 61, 60).model_copy(update={"qa_last_question": True})
    out = build_context(red, "qa_answer", RULES)
    assert "· kéo về đã dùng: 1/1 · còn 1' · câu cuối." in out


def _coding(level_dsa=True):
    ctx = at_state(S.in_coding)
    problem = CodingProblem(title="rw", difficulty=Difficulty.easy, statement="reverse_words(s): đảo thứ tự các từ.\nMột dấu cách giữa các từ.")
    ctx = ctx.model_copy(update={"assignment": ctx.assignment.model_copy(update={"problems": [problem] * 2})})
    return ctx


def _hint(ts, text):
    return _gen(ts, text, move="hint", trigger="coding_speech")


def test_coding_before_first_run():
    ctx = _coding()
    start = ctx.problem_started_at
    ctx = apply(ctx, CodeSnapshot(ts=start + 30, code="def f(s):\n    pass"))
    ctx = _at(ctx, start + 40, 300)
    out = build_context(ctx, "coding_silence", RULES)
    assert "- **Test:** chưa chạy.\n" in out
    assert "- **Lời ƯV:** (không có)" in out
    assert "**Đã hỏi trong bài:** chưa có." in out
    assert "- **Nhắc nói to đã dùng:** 0/2\n" in out
    assert "- **Sự kiện:** im lâu.\n" in out
    assert out.startswith("- **Phần:** coding interview, bài 1/2 (dễ, ")
    assert "đã chạy 0:40 · Python · Backend Intern.\n" in out
    assert "- **Đề:** reverse_words(s): đảo thứ tự các từ. Một dấu cách giữa các từ.\n" in out


def test_coding_context_like_c02_and_c06():
    ctx = _coding()
    s = ctx.problem_started_at
    ctx = apply(
        ctx,
        CodeSnapshot(ts=s + 10, code='def reverse_words(s):\n    return " ".join(s.split(" ")[::-1])'),
        _gen(s + 50, "Bạn định tách từ thế nào?", move="ask_approach", trigger="coding_speech"),
        CandidateSpoke(ts=s + 60, text="dạ em split theo dấu cách rồi đảo ngược ạ."),
        _hint(s + 250, "Nếu chỉ nhìn phần tử đầu, bạn biết chắc phần tử nào đứng đầu?"),
        CandidateSpoke(ts=s + 262, text="dạ cái nhỏ hơn ạ."),
        CodeRun(ts=s + 270, passed=2, total=3,
                failures=[TestFailure(input='reverse_words("  a  b ")', expected='"b a"', got='" b  a  "')]),
        CandidateSpoke(ts=s + 280, text="ơ sao lại sai nhỉ..."),
    )
    out = build_context(_at(ctx, s + 281, 100), "code_run", RULES)
    assert out.splitlines()[1:] == [
        "- **Đề:** reverse_words(s): đảo thứ tự các từ. Một dấu cách giữa các từ.",
        "- **Code:**",
        "  ```python",
        "  def reverse_words(s):",
        '      return " ".join(s.split(" ")[::-1])',
        "  ```",
        '- **Test (vừa chạy):** 2/3 pass. Fail: reverse_words("  a  b ") mong đợi "b a", nhận " b  a  ".',
        '- **Gợi ý đã dùng:** 1/2 — (4:10) Agent: "Nếu chỉ nhìn phần tử đầu, bạn biết chắc phần tử nào '
        'đứng đầu?" → ƯV: "dạ cái nhỏ hơn ạ." · **Đã hỏi trong bài:** (0:50) "Bạn định tách từ thế nào?" '
        '→ ƯV: "dạ em split theo dấu cách rồi đảo ngược ạ.".',
        "- **Sự kiện:** test fail.",
        "- **Lời ƯV:** ơ sao lại sai nhỉ...",
    ]
    # an earlier run shows its clock time; a hint request is recognised from the words
    later = apply(ctx, CandidateSpoke(ts=s + 300, text="anh cho em xin gợi ý thêm được không ạ?"))
    out = build_context(_at(later, s + 301, 80), "coding_speech", RULES)
    assert "- **Test (4:30):** 2/3 pass." in out
    assert "- **Sự kiện:** ƯV xin gợi ý." in out
    asked = build_context(
        apply(ctx, CandidateSpoke(ts=s + 300, text="đề có tính dấu cách đầu không ạ?")), "coding_speech", RULES)
    assert "- **Sự kiện:** ƯV hỏi." in asked
    said = build_context(
        apply(ctx, CandidateSpoke(ts=s + 300, text="em sửa lại rồi chạy lại")), "coding_speech", RULES)
    assert "- **Sự kiện:** ƯV nói." in said
    passed = apply(ctx, CodeRun(ts=s + 310, passed=3, total=3))
    assert "- **Sự kiện:** vừa chạy code, test qua hết." in build_context(_at(passed, s + 311, 60), "code_run", RULES)


def _long(prev_words, cur_words):
    """Q1 (agent + long answer), then main Q2 with a follow-up exchange of ``cur_words`` words each."""
    ctx = apply(
        _qa_base(),
        _main(QA0, "Câu chính 1?", 0, "qa_start"),
        CandidateSpoke(ts=QA0 + 5, text="trả lời một " + "chữ " * prev_words),
        _main(QA0 + 10, "Câu chính 2 đang hỏi?", 1),
        CandidateSpoke(ts=QA0 + 20, text="ý đầu " + "từ " * cur_words),
        _gen(QA0 + 30, "hỏi tiếp một?"),
        CandidateSpoke(ts=QA0 + 40, text="ý cuối " + "từ " * cur_words),
    )
    return _at(ctx, QA0 + 41, 100)


def test_long_session_is_trimmed_but_keeps_current_main():
    ctx = _long(700, 300)
    full = build_context(ctx, "qa_answer", InterviewRules(context_word_cap=10_000))
    out = build_context(ctx, "qa_answer", RULES)
    assert len(full.split()) > 1100 and len(out.split()) <= 1100
    # the previous question's pair goes first; every turn of the current question stays
    assert "Câu chính 1?" not in out and "trả lời một" not in out
    for kept in ("Câu chính 2 đang hỏi?", "ý đầu", "hỏi tiếp một?", "ý cuối"):
        assert kept in out
    assert "1. **Agent:** Câu chính 2 đang hỏi?" in out
    for label in ("- **Vị trí:**", "- **Kế hoạch:**", "- **Trạng thái:**"):
        assert label in out


def test_trim_never_drops_current_question_turns_even_over_cap():
    ctx = _long(50, 700)
    out = build_context(ctx, "qa_answer", RULES)
    assert len(out.split()) > 1100  # protected turns alone exceed the cap: returned as is
    assert "Câu chính 1?" not in out
    for kept in ("Câu chính 2 đang hỏi?", "ý đầu", "hỏi tiếp một?", "ý cuối"):
        assert kept in out


def test_cv_fallback_is_one_line():
    ctx = _q02()
    cv = "SV năm 3\nđồ án   nhóm\n\nFlask"
    out = build_context(ctx.model_copy(update={"request": ctx.request.model_copy(update={"cv": cv})}),
                        "qa_answer", RULES)
    assert "- **CV:** SV năm 3 đồ án nhóm Flask\n" in out


def _ask(ts, text, move="ask_approach"):
    return _gen(ts, text, move=move, trigger="coding_speech")


def test_coding_silence_after_answered_question_c05():
    ctx = _coding()
    s = ctx.problem_started_at
    ctx = apply(
        ctx,
        CodeSnapshot(ts=s + 20, code="def is_palindrome(s):\n    pass"),
        _ask(s + 40, "Bạn định làm hướng nào?"),
        CandidateSpoke(ts=s + 50, text="dạ em dùng hai con trỏ ạ."),
    )
    out = build_context(_at(ctx, s + 150, 200), "coding_silence", RULES)
    assert ('· **Đã hỏi trong bài:** (0:40) "Bạn định làm hướng nào?" → ƯV: "dạ em dùng hai con trỏ ạ.".'
            in out)
    assert out.endswith("- **Sự kiện:** im lâu.\n- **Lời ƯV:** (không có)\n")


def test_coding_reply_then_later_speech_c02():
    ctx = _coding()
    s = ctx.problem_started_at
    ctx = apply(
        ctx,
        _ask(s + 50, "Bạn tách từ thế nào?"),
        CandidateSpoke(ts=s + 60, text="dạ em split theo dấu cách ạ."),
        CandidateSpoke(ts=s + 70, text="ừm em chạy thử nha."),
        CandidateSpoke(ts=s + 80, text="ơ sao lại sai nhỉ..."),
    )
    out = build_context(_at(ctx, s + 81, 200), "coding_speech", RULES)
    assert ('· **Đã hỏi trong bài:** (0:50) "Bạn tách từ thế nào?" → ƯV: "dạ em split theo dấu cách ạ.".\n'
            in out)
    assert out.endswith("- **Sự kiện:** ƯV nói.\n- **Lời ƯV:** ừm em chạy thử nha. ơ sao lại sai nhỉ...\n")


def _with_probe(probe):
    ctx = _q02()
    qa = list(ctx.assignment.qa_questions)
    qa[1] = qa[1].model_copy(update={"probe": probe})
    qa[0] = qa[0].model_copy(update={"probe": "probe của câu K1"})
    return ctx.model_copy(update={"assignment": ctx.assignment.model_copy(update={"qa_questions": qa})})


def test_context_shows_probe_for_current_main():
    out = build_context(_with_probe("khi nào không nên đánh index"), "qa_answer", RULES)
    assert "Hướng hỏi tiếp gợi ý: khi nào không nên đánh index\n" in out
    assert out.count("Hướng hỏi tiếp gợi ý:") == 1  # only the current main, not K1 or K3


def test_context_has_no_probe_line_when_probe_is_empty():
    out = build_context(_with_probe(""), "qa_answer", RULES)
    assert "Hướng hỏi tiếp gợi ý" not in out


def test_ask_back_reask_is_labelled_as_a_reask():
    q = "Trong Python, tìm một phần tử trong list và trong dict khác nhau thế nào?"
    safe = QuestionDraft(source=QuestionSource.fixed, guard=GuardResult.fallback, move="ask_back_reask",
                         note="answers_candidate_question", final_source="safe_fallback")
    ctx = apply(_qa_base(), _main(QA0, q, 0, "qa_start"), CandidateSpoke(ts=QA0 + 20, text="Qdrant là gì?"),
                AgentTurn(ts=QA0 + 25, trigger="qa_answer", text="Mình nhắc lại: " + q, log=safe),
                CandidateSpoke(ts=QA0 + 40, text="Dạ em chưa rõ."))
    out = build_context(_at(ctx, QA0 + 41, 400), "qa_answer", RULES)
    assert "**Agent (nhắc lại):** Mình nhắc lại: " in out and "hỏi tiếp 1" not in out


def test_plan_line_lists_the_hr_approved_set_when_there_is_one():
    # merge with B11: the plan line shows the questions really asked (planned_qa), not the generated ones
    from app.contracts import HrOverrides

    base = _qa_base()
    approved = [QaQuestion(skill="HR", text="Vì sao bạn muốn đổi việc?", required=True),
                QaQuestion(skill="Docker", text="Docker khác máy ảo ở đâu?", probe="khi nào dùng máy ảo")]
    request = base.request.model_copy(update={"overrides": HrOverrides(qa_questions=approved)})
    ctx = apply(base.model_copy(update={"request": request}), _main(QA0, approved[0].text, 0, "qa_start"),
                CandidateSpoke(ts=QA0 + 20, text="dạ em muốn thử thách mới ạ."),
                _main(QA0 + 30, approved[1].text, 1))
    text = build_context(_at(ctx, QA0 + 40, 300), "qa_answer", RULES)
    assert "✓ K1 HR" in text and '▶ **K2 Docker** — câu chính: "Docker khác máy ảo ở đâu?"' in text
    assert "K3" not in text and "Python" not in text.split("**Kế hoạch:**")[1].split("\n")[0]
    assert "Hướng hỏi tiếp gợi ý: khi nào dùng máy ảo" in text


def test_cv_line_of_a_must_ask_question_uses_its_competency():
    # M4: a must-ask question is labelled "HR"; the CV evidence is looked up by its competency
    from app.contracts import HrOverrides

    base = _qa_base()
    plan = base.plan.model_copy(update={"skill_evidence": [SkillEvidence(name="docker", evidence="có dùng Docker Compose")]})
    approved = [QaQuestion(skill="HR", text="Bạn đóng gói ứng dụng bằng Docker thế nào?", required=True,
                           competency="Docker")]
    request = base.request.model_copy(update={"overrides": HrOverrides(qa_questions=approved)})
    ctx = apply(base.model_copy(update={"request": request, "plan": plan}),
                _main(QA0, approved[0].text, 0, "qa_start"))
    text = build_context(_at(ctx, QA0 + 10, 300), "qa_answer", RULES)
    assert "- **CV:** có dùng Docker Compose\n" in text and '▶ **K1 HR**' in text


# --- Task 5: the CV line follows the skill the current question names -------------------------------------------


def _cv_ctx(question: QaQuestion, evidence: list[SkillEvidence] | None, cv: str = "SV năm 3 đồ án nhóm Flask"):
    """Q&A with one asked main question and a plan carrying ``evidence`` (None: no plan evidence at all)."""
    base = _qa_base()
    assignment = base.assignment.model_copy(update={"qa_questions": [question]})
    plan = base.plan.model_copy(update={"skill_evidence": evidence or []})
    request = base.request.model_copy(update={"cv": cv})
    ctx = apply(base.model_copy(update={"assignment": assignment, "plan": plan, "request": request}),
                _main(QA0, question.text, 0, "qa_start"))
    return _at(ctx, QA0 + 10, 300)


def _cv_line(ctx) -> str:
    out = build_context(ctx, "qa_answer", RULES)
    lines = [ln for ln in out.split("\n") if ln.startswith("- **CV:** ")]
    return lines[0][len("- **CV:** "):] if lines else ""


def _v2_question(text: str) -> QaQuestion:
    return QaQuestion(skill="technical_depth", competency="technical_depth", text=text)


def test_cv_line_shows_the_evidence_named_in_the_current_question():
    ev = [SkillEvidence(name="Kafka", evidence="tối ưu consumer lag"), SkillEvidence(name="Python", evidence="Flask API")]
    line = _cv_line(_cv_ctx(_v2_question("Kể về lần bạn tối ưu Kafka"), ev))
    assert line == "tối ưu consumer lag"


def test_skill_names_with_symbols_match_whole_words():
    ev = [SkillEvidence(name="C++", evidence="ev-cpp"), SkillEvidence(name="Java", evidence="ev-java"),
          SkillEvidence(name="Node.js", evidence="ev-node"), SkillEvidence(name="CI/CD", evidence="ev-cicd"),
          SkillEvidence(name=".NET", evidence="ev-net")]

    def shown(text):
        return _cv_line(_cv_ctx(_v2_question(text), ev))

    assert shown("Bạn dùng C++ thế nào?") == "ev-cpp"
    assert shown("Bạn dùng c++, thế nào?") == "ev-cpp"  # case-insensitive, punctuation as boundary
    java_only = [SkillEvidence(name="Java", evidence="ev-java")]
    assert _cv_line(_cv_ctx(_v2_question("Bạn viết JavaScript ra sao?"), java_only)) == "Java: ev-java"  # no match
    assert shown("Bạn viết Java ra sao?") == "ev-java"
    assert shown("Bạn chạy Node.js thế nào?") == "ev-node"
    assert shown("Pipeline CI/CD của bạn ra sao?") == "ev-cicd"
    assert shown("Bạn dùng .NET Core thế nào?") == "ev-net"
    assert shown("Bạn dùng C++ và Node.js thế nào?") == "ev-cpp; ev-node"  # plan order


def test_skill_c_does_not_match_c_plus_plus_or_c_sharp():
    c_only = [SkillEvidence(name="C", evidence="ev-c")]
    for text in ("Bạn dùng C++ thế nào?", "Bạn dùng C# thế nào?", "Bạn dùng c#, c++ thế nào?"):
        assert _cv_line(_cv_ctx(_v2_question(text), c_only)) == "C: ev-c"  # no match: the summary
    assert _cv_line(_cv_ctx(_v2_question("Bạn viết C ra sao?"), c_only)) == "ev-c"
    assert _cv_line(_cv_ctx(_v2_question("Bạn viết C, Rust ra sao?"), c_only)) == "ev-c"
    both = [SkillEvidence(name="C", evidence="ev-c"), SkillEvidence(name="C++", evidence="ev-cpp"),
            SkillEvidence(name="C#", evidence="ev-cs")]
    assert _cv_line(_cv_ctx(_v2_question("Bạn dùng C++ thế nào?"), both)) == "ev-cpp"
    assert _cv_line(_cv_ctx(_v2_question("Bạn dùng C# thế nào?"), both)) == "ev-cs"
    assert _cv_line(_cv_ctx(_v2_question("Bạn dùng C thế nào?"), both)) == "ev-c"


def test_competency_lookup_ignores_spaces_and_unicode_form():
    import unicodedata

    # a must-ask question: its skill is "HR", its competency names the evidence (step 2)
    must = QaQuestion(skill="HR", competency="  Cơ sở dữ liệu ", text="Bạn kể về một dự án gần đây?")
    nfd = unicodedata.normalize("NFD", "CƠ SỞ DỮ LIỆU")
    ev = [SkillEvidence(name="Python", evidence="ev-py"), SkillEvidence(name=f" {nfd}  ", evidence="ev-db")]
    assert _cv_line(_cv_ctx(must, ev)) == "ev-db"
    plain = QaQuestion(skill="HR", competency="cơ sở dữ liệu", text="Bạn kể về một dự án gần đây?")
    assert _cv_line(_cv_ctx(plain, [SkillEvidence(name="Cơ sở dữ liệu", evidence="ev-db")])) == "ev-db"


def test_no_question_with_evidence_shows_the_evidence_summary():
    ev = [SkillEvidence(name="Python", evidence="Flask API"), SkillEvidence(name="Kafka", evidence="consumer lag")]
    ctx = _cv_ctx(_v2_question("Kể về Kafka"), ev)
    from app.agents.interview_core.context import _cv

    assert _cv(ctx, None) == "Python: Flask API; Kafka: consumer lag"  # step 3, never the CV text


def test_skill_java_matches_java_plus_spring_but_c_still_not_c_plus_plus():
    java = [SkillEvidence(name="Java", evidence="ev-java")]
    assert _cv_line(_cv_ctx(_v2_question("Bạn dùng Java+Spring thế nào?"), java)) == "ev-java"
    c_only = [SkillEvidence(name="C", evidence="ev-c")]
    for text in ("Bạn dùng C++ thế nào?", "Bạn dùng C# thế nào?"):
        assert _cv_line(_cv_ctx(_v2_question(text), c_only)) == "C: ev-c"


def test_no_match_shows_the_evidence_summary_capped():
    ev = [SkillEvidence(name="Python", evidence="x" * 160), SkillEvidence(name="Kafka", evidence="y" * 160)]
    line = _cv_line(_cv_ctx(_v2_question("Kể về một lần bạn xử lý sự cố"), ev))
    assert line.startswith("Python: ") and len(line) == 300


def test_without_plan_the_line_is_the_first_300_cv_chars():
    cv = "SV  năm 3\n" + "abc " * 200
    ctx = _cv_ctx(_v2_question("Kể về lần bạn tối ưu Kafka"), None, cv=cv).model_copy(update={"plan": None})
    assert ctx.plan is None
    line = _cv_line(ctx)
    assert line == " ".join(cv.split())[:300] and len(line) == 300


def test_plan_without_evidence_shows_the_first_300_cv_chars():
    cv = "SV  năm 3\n" + "abc " * 200
    ctx = _cv_ctx(_v2_question("Kể về lần bạn tối ưu Kafka"), None, cv=cv)
    assert ctx.plan is not None and ctx.plan.skill_evidence == []
    assert _cv_line(ctx) == " ".join(cv.split())[:300]


def test_blank_skill_names_never_match_or_show():
    ev = [SkillEvidence(name="", evidence="ev-empty"), SkillEvidence(name="  ", evidence="ev-space"),
          SkillEvidence(name="Python", evidence="ev-py")]
    assert _cv_line(_cv_ctx(_v2_question("Bạn làm gì?"), ev)) == "Python: ev-py"  # no match: summary, no blanks
    assert _cv_line(_cv_ctx(_v2_question("Bạn dùng Python ra sao?"), ev)) == "ev-py"
    only_blank = [SkillEvidence(name=" ", evidence="ev-space")]
    cv = "SV năm 3 đồ án nhóm Flask"
    assert _cv_line(_cv_ctx(_v2_question("Bạn làm gì?"), only_blank, cv=cv)) == cv  # nothing usable: the CV text


def test_skill_names_match_across_unicode_forms():
    import unicodedata

    ev = [SkillEvidence(name="Go", evidence="ev-go")]
    nfd = unicodedata.normalize("NFD", "Bạn gõ phím thế nào?")  # "gõ" is not the skill Go
    assert _cv_line(_cv_ctx(_v2_question(nfd), ev)) == "Go: ev-go"
    assert _cv_line(_cv_ctx(_v2_question(unicodedata.normalize("NFD", "Bạn viết Go thế nào?")), ev)) == "ev-go"
    vi = [SkillEvidence(name=unicodedata.normalize("NFD", "Cơ sở dữ liệu"), evidence="ev-db")]
    assert _cv_line(_cv_ctx(_v2_question("Bạn thiết kế cơ sở dữ liệu thế nào?"), vi)) == "ev-db"


def test_jd_line_lists_plan_skills():
    out = build_context(_cv_ctx(_v2_question("Kể về Kafka"), None), "qa_answer", RULES)
    assert "JD: sql, docker." in out


def test_competency_lookup_is_capped_like_the_other_steps():
    ev = [SkillEvidence(name="Docker", evidence=c * 150) for c in "xyz"]
    q = QaQuestion(skill="HR", text="Bạn đóng gói ứng dụng thế nào?", required=True, competency="docker")
    line = _cv_line(_cv_ctx(q, ev))
    assert line.startswith("x" * 150 + "; y") and len(line) == 300


def test_v1_competency_lookup_still_works():
    ev = [SkillEvidence(name="Docker", evidence="có dùng Docker Compose"), SkillEvidence(name="Python", evidence="Flask")]
    q = QaQuestion(skill="HR", text="Bạn đóng gói ứng dụng thế nào?", required=True, competency="docker")
    assert _cv_line(_cv_ctx(q, ev)) == "có dùng Docker Compose"
