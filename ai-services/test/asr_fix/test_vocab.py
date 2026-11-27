"""Từ vựng của buổi: tách thuật ngữ từ chữ tự do, ưu tiên theo nguồn, cắt trần, và độ phủ trên 5 hồ sơ kit."""
import json
from pathlib import Path

from app.asr_fix.vocab import MAX_TERMS, build_vocabulary, extract_terms, is_vi_syllable
from app.contracts import (
    AssignmentContract,
    CodingProblem,
    Competency,
    JdSkill,
    PlanContract,
    QaQuestion,
    QuizQuestion,
    ScoreColumn,
    SeniorityLevel,
    SkillEvidence,
    SkillKind,
)

PROFILES = Path(__file__).resolve().parents[2] / "evaluation" / "asr_fix" / "kit" / "profiles.json"


def cv_text(f: dict) -> str:
    """Cách ghép của keo VoxHire (adapters/voxhire.py): summary, skills nối ", ", experience, education."""
    return "\n".join(t for t in (f.get("summary"), ", ".join(f.get("skills") or []), f.get("experience"),
                                 f.get("education")) if t)


def make_plan(*skills: JdSkill, evidence: tuple[SkillEvidence, ...] = ()) -> PlanContract:
    return PlanContract(
        seniority_level=SeniorityLevel.junior,
        competencies=[Competency(name=ScoreColumn.technical_depth, weight=40),
                      Competency(name=ScoreColumn.problem_solving, weight=40),
                      Competency(name=ScoreColumn.communication, weight=20)],
        jd_skills=list(skills), skill_evidence=list(evidence))


def js(name: str, kind: SkillKind) -> JdSkill:
    return JdSkill(name=name, column=ScoreColumn.technical_depth, kind=kind)


JD = "Yêu cầu: có kinh nghiệm với Kafka, làm việc nhóm tốt."
CV = "Python, Redis"
PLAN = make_plan(js("FastAPI", SkillKind.core), js("Docker", SkillKind.jd_gap))
ASG = AssignmentContract(
    quiz=[QuizQuestion(prompt="q", options=["a", "b", "c", "d"], answer="A", skill="FastAPI")],
    qa_questions=[QaQuestion(skill="FastAPI", text="Bạn dùng Pydantic để làm gì?")],
    problems=[CodingProblem(title="Two Sum", difficulty="easy", statement="Tìm hai số có tổng bằng target.",
                            function_name="two_sum",
                            starter_code="import collections\n\ndef two_sum(nums, target):\n    pass\n")])


def test_extract_terms_keeps_terms_and_phrases():
    t = "Yêu cầu: thành thạo Python và FastAPI, hiểu async/await; thiết kế REST API, Git."
    assert extract_terms(t) == ["Python", "FastAPI", "async/await", "REST API", "Git"]
    assert extract_terms("dùng cache và index cho bảng") == ["cache", "index"]
    assert extract_terms("em làm ở đây a") == []


def test_extract_terms_edge_rules():
    assert extract_terms("Node.js, C++ và C#, Python.") == ["Node.js", "C++", "C#", "Python"]  # dấu chấm cuối câu mới tách
    assert extract_terms("Python Kafka Redis Docker") == ["Python", "Kafka", "Redis", "Docker"]  # dãy > 3: từng token
    assert extract_terms("Redis  Docker") == ["Redis", "Docker"]  # hai dấu cách: không thành cụm
    assert extract_terms("fastapi, FastAPI, FASTAPI") == ["fastapi"]  # trùng không phân biệt hoa thường: giữ đầu
    assert extract_terms("có 2 năm, dùng k8s và s3") == ["k8s", "s3"]  # có chữ số thì giữ; token 1 ký tự bỏ


def test_vocabulary_priority_qa_vs_coding():
    qa = build_vocabulary(jd=JD, cv=CV, plan=PLAN, assignment=ASG)
    assert qa.index("FastAPI") < qa.index("Docker") < qa.index("Redis") < qa.index("Kafka") < qa.index("two_sum")
    assert qa.index("Pydantic") < qa.index("two_sum")  # câu hỏi Q&A đứng trước đề bài
    coding = build_vocabulary(jd=JD, cv=CV, plan=PLAN, assignment=ASG, phase="coding")
    assert coding[:2] == ["two_sum", "collections"]
    assert coding.index("Two Sum") < coding.index("FastAPI")  # phần đề bài lên đầu
    assert sorted(qa) == sorted(coding)  # cùng tập, khác thứ tự


def test_vocabulary_plan_skill_order_and_evidence():
    plan = make_plan(js("MongoDB", SkillKind.verify_cv), js("Kafka", SkillKind.jd_gap), js("thiết kế REST API", SkillKind.core),
                     evidence=(SkillEvidence(name="Terraform", evidence="đã dùng"),))
    v = build_vocabulary(jd="", cv="", plan=plan)
    assert v == ["REST API", "Kafka", "MongoDB", "Terraform"]  # core, jd_gap, verify_cv; tên có dấu qua extract_terms


def test_vocabulary_ignores_default_solution_and_reads_imports():
    asg = AssignmentContract(
        quiz=ASG.quiz, qa_questions=ASG.qa_questions,
        problems=[CodingProblem(title="x", difficulty="easy", statement="y",
                                starter_code="import os.path\nfrom collections import deque\nfrom . import local\n"
                                             "import numpy as np, pandas\n",
                                starter_files={"main.py": "from fastapi import FastAPI\n"})])
    v = build_vocabulary(jd="", cv="", assignment=asg, phase="coding")
    assert "solution" not in v
    assert v[:5] == ["os", "collections", "numpy", "pandas", "fastapi"]


def test_vocabulary_without_plan_or_assignment():
    assert build_vocabulary(jd=JD, cv=CV) == ["Python", "Redis", "Kafka"]


def test_vocabulary_is_capped_and_deduped():
    many = ", ".join(f"Lib{chr(97 + i // 26)}{chr(97 + i % 26)}" for i in range(100))
    v = build_vocabulary(jd=many, cv="")
    assert MAX_TERMS == 60 and len(v) == 60 and v == extract_terms(many)[:60]
    assert len(build_vocabulary(jd=many, cv="", max_terms=10)) == 10
    d = build_vocabulary(jd="fastapi", cv="FastAPI", plan=make_plan(js("FASTAPI", SkillKind.core)))
    assert d == ["FASTAPI"]  # một thuật ngữ, giữ cách viết đầu


def test_kit_profiles_recall():
    profiles = json.loads(PROFILES.read_text(encoding="utf-8"))
    assert len(profiles) == 5
    for p in profiles:
        text = p["jd_text"] + " " + cv_text(p["cv_fields"])
        v = {t.lower() for t in build_vocabulary(jd=p["jd_text"], cv=cv_text(p["cv_fields"]))}
        want = p["vocabulary_realistic"]
        assert sum(t.lower() in v for t in want) / len(want) >= 0.9, p["id"]
        assert all(t in text.lower() for t in v), p["id"]


# ---------- review của Task 3: JD tiếng Anh, dấu markdown ----------

ENGLISH_JD = Path(__file__).resolve().parents[3] / "data" / "fixtures" / "jd_ai_engineer.md"  # JD mẫu của repo (tracked)
STOPWORDS = {"for", "and", "of", "with", "are", "from", "or", "have", "one", "other", "least"}


def test_english_jd_keeps_tech_terms_inside_the_cap():
    v = build_vocabulary(jd=ENGLISH_JD.read_text(encoding="utf-8"), cv="")
    assert len(v) == 60
    assert {"Docker", "MLOps", "RAG", "LLM", "vLLM", "Python/FastAPI"} <= {w for t in v for w in t.split()}
    # trước: Docker ở vị trí 75 (bị cắt); nay các thuật ngữ mạnh đứng đầu phần JD
    assert v.index("Docker") == 23 and "Python/FastAPI services" in v and "solid Python" in v
    assert v.index("LLM") < v.index("Docker") < v.index("vLLM") < v.index("sample")  # mạnh trước chữ thường thuần
    assert not STOPWORDS & {t.lower() for t in v}  # từ chức năng không thành thuật ngữ
    assert not any(w in STOPWORDS for t in v for w in t.lower().split())  # cũng không nằm trong cụm


def test_strong_terms_come_before_plain_lowercase_within_a_source():
    jd = "tuning cache và Docker, index, async/await, k8s"
    assert build_vocabulary(jd=jd, cv="") == ["Docker", "async/await", "k8s", "tuning cache", "index"]
    assert extract_terms(jd) == ["tuning cache", "Docker", "index", "async/await", "k8s"]  # extract_terms giữ thứ tự xuất hiện
    # thứ tự giữa các nguồn không đổi: CV (cả chữ thường) vẫn đứng trước JD
    assert build_vocabulary(jd="Kafka", cv="cache") == ["cache", "Kafka"]


def test_stopword_list_keeps_upper_case_and_tech_words():
    assert extract_terms("Work with IT and OR logic, or the SQL") == ["Work", "IT", "OR logic", "SQL"]  # IT / OR viết hoa giữ


def test_markdown_and_ellipsis_glued_tokens_split_cleanly():
    t = "Qdrant… `docker` **Redis** “Kafka” \"Git\" • Linux | Nginx"
    assert extract_terms(t) == ["Qdrant", "docker", "Redis", "Kafka", "Git", "Linux", "Nginx"]


def test_unaccented_vietnamese_cv_is_not_vocabulary():
    assert extract_terms("Sinh vien nam cuoi, biet Python va SQL.") == ["Python", "SQL"]


def test_vietnamese_diphthongs_are_syllables():
    for tok in ("vien", "biet", "cuoi", "nguoi", "khuyen", "thuong", "ruou", "tieu", "yeu", "hoai", "khuya"):
        assert is_vi_syllable(tok), tok


def test_title_case_tech_words_stay():
    assert extract_terms("Go, Rust, Vue, Docker") == ["Go", "Rust", "Vue", "Docker"]


def test_title_case_tech_names_that_look_vietnamese_stay():
    assert extract_terms("Bun, Gin, Lua, Vim, Pip, Nim") == ["Bun", "Gin", "Lua", "Vim", "Pip", "Nim"]
    assert extract_terms("Python, Lua, Bun") == ["Python", "Lua", "Bun"]
    assert extract_terms("Root cause analysis") == ["Root cause analysis"]
    assert extract_terms("Two Sum") == ["Two Sum"]


def test_weak_title_word_next_to_unaccented_vietnamese_is_dropped():
    assert extract_terms("Toi biet Python Nam nay") == ["Python"]
    assert extract_terms("Sinh Vien nam cuoi") == []


def test_double_o_english_words_are_not_vietnamese_syllables():
    # "oo" (the unaccented "xoong") made boot / loop / root read as Vietnamese: dropped (final review, 20/11)
    for tok in ("boot", "loop", "root", "noon", "moon", "boom", "soon"):
        assert not is_vi_syllable(tok), tok
    assert extract_terms("boot loop, root") == ["boot loop", "root"]
