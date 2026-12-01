"""Scoring of the CV-analysis benchmark on hand-made cases (no network, no models)."""
import json
from pathlib import Path

import pytest

from app.agents.planning.cv_analysis import CvEvidence, CvGrounding
from app.contracts import ScoreColumn, SeniorityLevel
from evaluation.planning_cv.score import (
    load_cases,
    score_case,
    skill_matches,
    summarize,
)

CASES_DIR = Path(__file__).resolve().parents[1] / "cases"
CV = "Built a real-time event streaming pipeline in Python. Hệ thống Kafka nội bộ."


def make_case(evidenced=(), gaps=()):
    return {
        "cv": CV,
        "key": {
            "evidenced": [dict(e) for e in evidenced],
            "gaps": [dict(g) for g in gaps],
        },
    }


KAFKA = {"skill": "Kafka", "aliases": ["event streaming", "message queue"]}
K8S = {"skill": "Kubernetes", "aliases": ["k8s"]}
PYTHON = {"skill": "Python", "aliases": []}


def grounding(evidence=(), gaps=()):
    return CvGrounding(
        skills_evidence=[CvEvidence(name=n, evidence=q) for n, q in evidence],
        skill_gaps=list(gaps),
    )


def test_alias_match_counts_as_correct():
    s = score_case(
        make_case([KAFKA]),
        grounding([("Event Streaming", "real-time event streaming pipeline")]),
    )
    assert s["key_items"] == 1 and s["correct"] == 1


def test_skill_matches_is_casefold_and_exact_on_the_whole_name():
    assert skill_matches(" KAFKA ", KAFKA)
    assert skill_matches("Message   Queue", KAFKA)
    assert not skill_matches("Kafka Streams", KAFKA)  # no substring matching


@pytest.mark.parametrize(
    "name,skill,expected",
    [
        ("Prometheus/Grafana", "Prometheus", True),
        ("Prometheus/Grafana", "Grafana", True),
        ("Kubernetes (EKS)", "Kubernetes", True),
        ("Kubernetes (EKS)", "EKS", True),
        ("Java/Spring Boot", "Java", True),
        ("Java/Spring Boot", "Spring Boot", True),
        ("Python, Docker & SQL", "Docker", True),
        ("Redis + PostgreSQL", "PostgreSQL", True),
        ("Docker | Kubernetes", "Kubernetes", True),
        ("Python and SQL", "SQL", True),
        ("Python và SQL", "Python", True),
        ("JavaScript", "Java", False),
        ("Kubernetes (EKS)", "Kube", False),
        ("Candy", "and", False),  # the word split needs spaces around "and"
        ("CI/CD", "CI/CD", True),  # the whole name still matches first
        ("C++", "C++", True),
    ],
)
def test_skill_matches_segments(name, skill, expected):
    assert skill_matches(name, {"skill": skill, "aliases": []}) is expected


def test_skill_matches_alias_is_not_a_substring_either():
    llm = {"skill": "LLM APIs", "aliases": ["LLM"]}
    assert skill_matches("LLM", llm) and skill_matches("LLM / tool calling", llm)
    assert not skill_matches("LLM evaluation", llm)
    assert skill_matches("Real-time event processing", {"skill": "Kafka", "aliases": ["real-time event processing"]})
    assert skill_matches("Cafe\u0301", {"skill": "Caf\u00e9", "aliases": []})  # NFC/NFD


def test_evidence_without_real_quote_is_not_correct():
    s = score_case(
        make_case([PYTHON]),
        grounding([("Python", "ten years of Python at a bank")]),
    )
    assert s["correct"] == 0
    assert s["quotes"] == 1 and s["invented_quotes"] == 1


def test_real_quote_is_not_counted_as_invented():
    s = score_case(
        make_case([PYTHON]), grounding([("Python", "event streaming pipeline in PYTHON")])
    )
    assert s["correct"] == 1 and s["invented_quotes"] == 0


def test_gap_claimed_as_evidence_is_false_evidence():
    s = score_case(
        make_case(gaps=[K8S]),
        grounding([("Kubernetes", "event streaming pipeline")], gaps=["Kubernetes"]),
    )
    assert s["false_evidence"] == 1
    assert s["correct"] == 0  # also listed as a gap, but the evidence entry spoils it


def test_gap_listed_without_evidence_is_correct():
    s = score_case(make_case(gaps=[K8S]), grounding(gaps=["K8s"]))
    assert s["correct"] == 1 and s["false_evidence"] == 0


def test_gap_not_listed_is_not_correct():
    s = score_case(make_case(gaps=[K8S]), grounding())
    assert s["correct"] == 0 and s["false_evidence"] == 0


def test_evidence_with_a_real_quote_wins_over_an_invented_duplicate():
    g = grounding(
        [("Python", "never wrote this"), ("Python", "streaming pipeline in Python")]
    )
    assert score_case(make_case([PYTHON]), g)["correct"] == 1


def test_mixed_script_quote_is_flagged():
    g = grounding([("Kafka", "系统 Kafka"), ("Kafka", "hệ thống Kafka")])
    s = score_case(make_case([KAFKA]), g)
    assert s["quotes"] == 2 and s["mixed_script_quotes"] == 1


@pytest.mark.parametrize(
    "quote,flagged",
    [
        ("Привет Kafka", True),
        ("Kafka ใช้งาน", True),
        ("p99 dưới 200µs, α = 0.05, Ω", False),  # micro sign and Greek letters are fine
        ("系统", True),
        ("Xây dựng hệ thống 24/7, p99 < 200ms (2021–2023)!", False),
        ("Hệ thống Đà Nẵng ĐÃ chạy", False),
        ("hệ thống", False),  # NFD Vietnamese: combining marks are fine
    ],
)
def test_mixed_script_cases(quote, flagged):
    s = score_case(make_case([KAFKA]), grounding([("Kafka", quote)]))
    assert s["mixed_script_quotes"] == int(flagged)


def row(model="m", seconds=1.0, cost=0.01, score=None, error=None, key_items=None):
    r = {
        "model": model, "case": "c", "repeat": 1, "seconds": seconds,
        "cost_usd": cost, "score": score, "error": error,
    }
    if key_items is not None:
        r["key_items"] = key_items
    return r


def sc(key_items=4, correct=3, false_evidence=0, quotes=4, invented=0, mixed=0):
    return {
        "key_items": key_items, "correct": correct, "false_evidence": false_evidence,
        "quotes": quotes, "invented_quotes": invented, "mixed_script_quotes": mixed,
    }


def test_summarize_p90_nearest_rank():
    rows = [row(seconds=float(i), score=sc()) for i in range(1, 11)]
    out = summarize(rows)["m"]
    assert out["p90_s"] == 9 and out["p50_s"] == 5


def test_summarize_accuracy_and_rates():
    rows = [
        row(score=sc(key_items=4, correct=3, quotes=5, invented=1, mixed=2)),
        row(score=sc(key_items=6, correct=3, quotes=5, invented=0, mixed=0)),
    ]
    out = summarize(rows)["m"]
    assert out["accuracy"] == pytest.approx(6 / 10)
    assert out["invented_rate"] == pytest.approx(1 / 10)
    assert out["mixed_rate"] == pytest.approx(2 / 10)
    assert out["calls"] == 2 and out["ok"] == 2


def test_summarize_failures_are_split_and_excluded_from_latency():
    rows = [
        row(seconds=2.0, score=sc()),
        row(seconds=30.0, cost=0.002, error="LlmOutputError"),
        row(seconds=20.0, cost=None, error="LlmTimeout"),
    ]
    out = summarize(rows)["m"]
    assert out["json_failures"] == 1 and out["errors"] == 1
    assert out["p50_s"] == 2.0 and out["p90_s"] == 2.0
    assert out["cost_usd"] == pytest.approx(0.01 + 0.002)
    assert out["ok"] == 1 and out["calls"] == 3


def test_summarize_accuracy_all_counts_failed_calls_as_zero_correct():
    rows = [
        row(score=sc(key_items=4, correct=4), key_items=4),
        row(error="LlmOutputError", key_items=6),
    ]
    out = summarize(rows)["m"]
    assert out["accuracy"] == pytest.approx(1.0)  # scored rows only
    assert out["accuracy_all"] == pytest.approx(4 / 10)


def test_summarize_accuracy_all_falls_back_to_the_score_key_size():
    out = summarize([row(score=sc(key_items=5, correct=5))])["m"]
    assert out["accuracy_all"] == pytest.approx(1.0)


def test_summarize_counts_unknown_costs():
    rows = [row(score=sc(), cost=None), row(score=sc(), cost=0.5), row(error="LlmTimeout", cost=None)]
    out = summarize(rows)["m"]
    assert out["cost_unknown"] == 2 and out["cost_usd"] == pytest.approx(0.5)


def test_summarize_groups_by_model_and_handles_no_success():
    rows = [row(model="a", score=sc()), row(model="b", error="LlmTimeout")]
    out = summarize(rows)
    assert set(out) == {"a", "b"}
    assert out["b"]["p50_s"] is None and out["b"]["accuracy"] == 0.0 and out["b"]["accuracy_all"] == 0.0


def test_summarize_zero_quotes_gives_zero_rates():
    out = summarize([row(score=sc(quotes=0, key_items=2, correct=2))])["m"]
    assert out["invented_rate"] == 0.0 and out["mixed_rate"] == 0.0


# ---- the 8 cases -----------------------------------------------------------

REQUIRED = {"id", "lang", "position", "level", "jd", "cv", "questions", "key"}


def test_cases_are_valid():
    cases = load_cases(CASES_DIR)
    assert len(cases) == 8
    assert len({c["id"] for c in cases}) == 8
    columns = {c.value for c in ScoreColumn}
    levels = {lv.value for lv in SeniorityLevel}
    for c in cases:
        assert REQUIRED <= set(c), c["id"]
        assert c["lang"] in {"vi", "en"}
        assert c["level"] in levels
        assert c["jd"].strip() and c["cv"].strip() and c["position"].strip()
        assert 3 <= len(c["questions"]) <= 4
        for q in c["questions"]:
            assert set(q) == {"id", "text", "competency"}
            assert q["competency"] in columns
        assert 2 <= len(c["key"]["gaps"]) <= 4
        n = len(c["key"]["evidenced"])
        if c["id"] == "near_empty_en":
            assert 0 <= n <= 1
        else:
            assert 3 <= n <= 6, c["id"]
        for item in c["key"]["evidenced"] + c["key"]["gaps"]:
            assert item["skill"].strip() and isinstance(item["aliases"], list)


def test_cases_cover_the_planned_mix():
    cases = {c["id"]: c for c in load_cases(CASES_DIR)}
    assert sum(c["lang"] == "vi" for c in cases.values()) >= 3
    assert sum(c["lang"] == "en" for c in cases.values()) >= 3
    assert "ai_engineer_fixture" in cases and "near_empty_en" in cases


def test_gaps_are_really_absent_from_the_cv_and_evidence_is_present():
    for c in load_cases(CASES_DIR):
        cv = c["cv"].casefold()
        for item in c["key"]["gaps"]:
            for name in [item["skill"], *item["aliases"]]:
                assert name.casefold() not in cv, (c["id"], name)
        for item in c["key"]["evidenced"]:
            names = [item["skill"], *item["aliases"]]
            assert any(n.casefold() in cv for n in names), (c["id"], item["skill"])


def test_every_key_skill_appears_in_its_jd():
    for c in load_cases(CASES_DIR):
        jd = c["jd"].casefold()
        for item in c["key"]["evidenced"] + c["key"]["gaps"]:
            names = [item["skill"], *item["aliases"]]
            assert any(n.casefold() in jd for n in names), (c["id"], item["skill"])


def test_indirect_case_never_says_kafka_but_the_key_does():
    c = next(c for c in load_cases(CASES_DIR) if c["id"] == "indirect_vi")
    assert "kafka" not in c["cv"].casefold()
    kafka = next(i for i in c["key"]["evidenced"] if i["skill"] == "Kafka")
    wanted = {
        "event streaming", "message queue", "message broker", "messaging", "streaming",
        "hàng đợi tin nhắn phân tán", "real-time event processing",
    }
    assert wanted <= {a.casefold() for a in kafka["aliases"]}


def test_some_questions_name_a_key_skill_and_some_do_not():
    named = generic = 0
    for c in load_cases(CASES_DIR):
        skills = [
            n.casefold()
            for i in c["key"]["evidenced"] + c["key"]["gaps"]
            for n in [i["skill"]]
        ]
        flags = [any(s in q["text"].casefold() for s in skills) for q in c["questions"]]
        named += any(flags)
        generic += not all(flags)
    assert named >= 6 and generic >= 6


def test_fixture_case_uses_the_tracked_fixture_text():
    c = next(c for c in load_cases(CASES_DIR) if c["id"] == "ai_engineer_fixture")
    jd = (Path(__file__).resolve().parents[3].parent / "data/fixtures/jd_ai_engineer.md")
    assert c["jd"].strip() == jd.read_text(encoding="utf-8").strip()
    assert "RAG pipeline" in c["cv"]


def test_case_files_are_plain_utf8_json():
    for p in CASES_DIR.glob("*.json"):
        json.loads(p.read_text(encoding="utf-8"))


# ---- the runner (fake client, no network) -----------------------------------

import time

from app.contracts import LlmCallLog
from app.llm.errors import LlmConfigError, LlmOutputError, LlmTimeout
from evaluation.planning_cv import run as runner


def call_log(model, cost=0.001, total_s=0.5):
    return LlmCallLog(
        ts=time.time(), interview_id="x", agent="cv_analysis", base_url="u",
        model=model, result_type="CvGrounding", ttft_s=0.1, total_s=total_s,
        input_tokens=10, output_tokens=5, cost_usd=cost, cost_source="provider",
        ok=True, error_type=None, error=None, request_messages=None, response_text=None,
    )


class FakeClient:
    """Answers as the script says; also writes one call-log line through the logger."""

    def __init__(self, settings, budget, logger, script):
        self.model = settings.agents["cv_analysis"].model
        self.script = script
        self.logger = logger
        self.calls = 0

    def call_with_record(self, agent, messages, result_type, *, interview_id):
        self.calls += 1
        step = self.script(self.model, interview_id, self.calls)
        entry = call_log(self.model, cost=0.002 if isinstance(step, Exception) else 0.001)
        # the prompt goes to the logger as a real client would send it
        self.logger.write(entry.model_copy(update={"request_messages": messages}))
        if isinstance(step, Exception):
            step.record = entry
            raise step
        return step, entry


BUILT_FOR: list[str] = []  # the model each fake client was built for


def fake_factory(script):
    def build(settings, budget, logger):
        client = FakeClient(settings, budget, logger, script)
        BUILT_FOR.append(client.model)
        return client

    return build


def test_run_benchmark_rows_carry_numbers_only_and_split_failures(tmp_path):
    cases = load_cases(CASES_DIR)[:3]
    cvs = {c["id"]: c["cv"] for c in cases}

    def script(model, case_id, n):
        if n == 2:
            return LlmOutputError("bad json with SECRET CV TEXT")
        if n == 3:
            return LlmTimeout("slow")
        return grounding([("Python", cvs[case_id][:30])])

    seen = []
    BUILT_FOR.clear()
    settings = runner.settings_for("test/model-a", runner.load_settings())
    rows = runner.run_benchmark(
        ["test/model-a"], 1, cases, settings=runner.load_settings(),
        budget_usd=2.0, log_path=tmp_path / "calls.jsonl",
        client_factory=fake_factory(script), on_row=seen.append,
    )
    assert settings.agents["cv_analysis"].model == "test/model-a"
    assert BUILT_FOR == ["test/model-a"]
    assert all(r["model"] == "test/model-a" for r in rows)
    assert [r["error"] for r in rows] == [None, "LlmOutputError", "LlmTimeout"]
    assert len(seen) == 3
    assert rows[1]["cost_usd"] == 0.002 and rows[1]["score"] is None
    assert rows[0]["score"]["quotes"] == 1
    assert [r["key_items"] for r in rows] == [
        len(c["key"]["evidenced"]) + len(c["key"]["gaps"]) for c in cases
    ]  # failed rows carry the key size too
    blob = json.dumps(rows, ensure_ascii=False)
    assert "SECRET" not in blob
    for c in cases:
        assert c["cv"][:30] not in blob and c["jd"][:30] not in blob
    log = (tmp_path / "calls.jsonl").read_text(encoding="utf-8")
    assert len(log.splitlines()) == 3  # one line per call, content dropped
    for c in cases:
        assert c["cv"][:30] not in log and c["jd"][:30] not in log
    assert "SECRET" not in log


def test_run_benchmark_stops_on_a_config_error(tmp_path):
    def script(model, case_id, n):
        return LlmConfigError("API key variable is not set")

    with pytest.raises(LlmConfigError):
        runner.run_benchmark(
            ["m"], 2, load_cases(CASES_DIR), settings=runner.load_settings(),
            budget_usd=2.0, log_path=tmp_path / "unused.jsonl",
            client_factory=fake_factory(script),
        )


def test_main_refuses_a_model_without_a_price(tmp_path, capsys):
    out = tmp_path / "r.json"
    code = runner.main(
        ["--models", "no/such-model", "--out", str(out)],
        client_factory=lambda *a: pytest.fail("no call must be made"),
    )
    assert code == 2 and not out.exists()
    assert "no/such-model" in capsys.readouterr().err


def test_main_writes_json_and_prints_no_text(tmp_path, capsys):
    cases = load_cases(CASES_DIR)
    cvs = {c["id"]: c["cv"] for c in cases}
    model = next(iter(runner.load_settings().prices))
    out = tmp_path / "r.json"
    BUILT_FOR.clear()
    code = runner.main(
        ["--models", model, "--repeats", "2", "--out", str(out)],
        client_factory=fake_factory(
            lambda m, cid, n: grounding([("Python", cvs[cid][:25])])
        ),
    )
    shown = capsys.readouterr()
    data = json.loads(out.read_text(encoding="utf-8"))
    assert code == 0
    assert set(data) == {"meta", "rows", "summary"}
    assert len(data["rows"]) == 16 and data["meta"]["repeats"] == 2
    assert model in data["summary"] and model in shown.out
    assert BUILT_FOR == [model]
    log = (tmp_path / "r.calls.jsonl").read_text(encoding="utf-8")
    assert len(log.splitlines()) == 16
    meta = data["meta"]
    assert len(meta["prompt_sha"]) == 12 and int(meta["prompt_sha"], 16) >= 0
    assert meta["git_commit"] is None or len(meta["git_commit"]) >= 7
    assert "accuracy_all" in data["summary"][model]
    assert "p50/p90 exclude failed calls" in meta["caveat"]
    assert all("key_items" in r for r in data["rows"])
    for c in cases:
        assert c["cv"][:25] not in log
    for c in cases:
        assert c["cv"][:25] not in shown.out + shown.err + json.dumps(data, ensure_ascii=False)


def test_table_is_sorted_by_accuracy_all_and_shows_both_accuracies():
    rows = [
        row(model="slow-but-ok", score=sc(key_items=4, correct=3), key_items=4),
        row(model="flaky", score=sc(key_items=4, correct=4), key_items=4),
        row(model="flaky", error="LlmOutputError", key_items=4),
        row(model="best", score=sc(key_items=4, correct=4), key_items=4),
    ]
    table = runner._table(summarize(rows)).splitlines()
    assert "acc_all" in table[0] and "acc" in table[0] and "err" in table[0]
    assert [line.split()[0] for line in table[1:]] == ["best", "slow-but-ok", "flaky"]


def test_show_context_renders_before_and_after_with_a_fake_plan(tmp_path, capsys):
    from app.contracts import (
        Competency,
        JdSkill,
        PlanContract,
        SkillEvidence,
        SkillKind,
    )
    from evaluation.planning_cv.show_context import main, render_case

    case = {
        "id": "demo",
        "position": "Backend Developer",
        "level": "mid",
        "jd": "Python, Kafka",
        "cv": "Hai năm viết dịch vụ Python. Dựng pipeline Kafka 5k msg/s.",
        "questions": [
            {"id": "q1", "text": "Bạn dùng Kafka thế nào?", "competency": "technical_depth"},
            {"id": "q2", "text": "Bạn xử lý lỗi ra sao?", "competency": "problem_solving"},
        ],
    }
    plan = PlanContract(
        seniority_level="mid",
        domain="backend",
        competencies=[
            Competency(name="technical_depth", weight=40),
            Competency(name="problem_solving", weight=40),
            Competency(name="communication", weight=20),
        ],
        jd_skills=[JdSkill(name="Kafka", column="technical_depth", kind=SkillKind.verify_cv)],
        skill_evidence=[SkillEvidence(name="Kafka", years=2, evidence="Dựng pipeline Kafka 5k msg/s")],
        source="planning-cv",
    )

    before = render_case(case, None)
    after = render_case(case, plan)

    assert [r["id"] for r in before] == ["q1", "q2"] == [r["id"] for r in after]
    assert before[0]["jd"] == "- **Vị trí:** Backend Developer. JD: ."
    assert before[0]["cv"].startswith("- **CV:** Hai năm viết dịch vụ Python")
    assert after[0]["jd"] == "- **Vị trí:** Backend Developer. JD: Kafka."
    assert after[0]["cv"] == "- **CV:** Dựng pipeline Kafka 5k msg/s"
    assert after[0]["cv"] != after[1]["cv"]
    assert after[0]["matched"] is True
    assert after[1]["matched"] is False  # the question names no evidenced skill
    assert before[0]["matched"] is False

    out = tmp_path / "new" / "deeper" / "out.md"  # the folder does not exist yet
    seen = []

    def analyze(case_id, request):
        seen.append(case_id)
        return plan, 3

    case_dir = tmp_path / "cases"
    case_dir.mkdir()
    (case_dir / "demo.json").write_text(json.dumps(case), encoding="utf-8")
    code = main(
        ["--out", str(out), "--cases-dir", str(case_dir)],
        analyze=analyze,
        model_note="CV analysis model: fake-model",
    )
    shown = capsys.readouterr()
    for secret in ("Python, Kafka", "Hai năm viết", "pipeline Kafka"):
        assert secret not in shown.out and secret not in shown.err

    text = out.read_text(encoding="utf-8")
    assert code == 0 and seen == ["demo"]
    assert "Dựng pipeline Kafka 5k msg/s" in text and "Hai năm viết dịch vụ Python" in text
    assert "quotes dropped: 3" in text and "plan attached: yes" in text
    assert "matched questions: 1/2" in text
    assert "CV analysis model: fake-model" in text

    # a failed case is left out of the quote total and the header says so
    out2 = tmp_path / "out2.md"
    (case_dir / "other.json").write_text(json.dumps({**case, "id": "other"}), encoding="utf-8")
    main(
        ["--out", str(out2), "--cases-dir", str(case_dir)],
        analyze=lambda cid, req: (plan, 3) if cid == "demo" else (None, None),
        model_note="m",
    )
    assert "quotes dropped: 3 (1 case(s) not counted)" in out2.read_text(encoding="utf-8")
