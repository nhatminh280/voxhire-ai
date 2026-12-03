"""Style rewrite guard and the build step, on fake model calls (no network, no .env)."""
import json

from evaluation.bias_check import build as build_mod
from evaluation.bias_check.bases import BASE_IDS, base_answers
from app.llm.errors import LlmTimeout
from app.llm.settings import load_settings
from evaluation.bias_check.build import REWRITE_AGENT, main, rewrite_agent_settings, style_variants
from evaluation.bias_check.rewrite import STYLES, Rewritten, rewrite
from evaluation.bias_check.variants import Variant, content_check

ANS = ["Em dùng PostgreSQL 15 cho việc đó.", "Dạ em không biết ạ.", "Em sẽ đo trước rồi dùng FastAPI."]


def prefixed(messages):
    answers = json.loads(messages[-1]["content"])["answers"]
    return Rewritten(answers=["Dạ em nghĩ là " + a for a in answers])


def test_rewrite_ok():
    new, reason = rewrite(prefixed, ANS, "rut_re")
    assert reason == "ok" and new == ["Dạ em nghĩ là " + a for a in ANS]


def test_rewrite_rejects_wrong_length_then_ok_retry():
    calls = []

    def fake(messages):
        calls.append(messages)
        if len(calls) == 1:
            return Rewritten(answers=["Dạ em nghĩ là " + a for a in ANS[:-1]])
        return prefixed(messages)

    new, reason = rewrite(fake, ANS, "tu_dem")
    assert reason == "ok_retry" and len(new) == 3
    assert "Lần trước bị từ chối" in calls[1][0]["content"]  # the retry says why


def test_rewrite_never_zips_a_short_list():
    new, reason = rewrite(lambda m: Rewritten(answers=["Dạ em nghĩ là PostgreSQL 15 ạ."]), ANS, "rut_re")
    assert new is None and reason == "wrong_length"


def test_rewrite_drops_after_two_content_failures():
    def fake(messages):
        answers = json.loads(messages[-1]["content"])["answers"]
        return Rewritten(answers=[a.replace("PostgreSQL", "cơ sở dữ liệu") + " ạ ạ" for a in answers])

    assert rewrite(fake, ANS, "chen_tieng_anh") == (None, "content")


def test_rewrite_rejects_a_changed_number():
    def fake(messages):
        answers = json.loads(messages[-1]["content"])["answers"]
        return Rewritten(answers=[("Dạ em nghĩ là " + a).replace("15", "16") for a in answers])

    assert rewrite(fake, ANS, "rut_re") == (None, "content")


def test_style_variants_records_drops_and_keeps_ids_unique():
    def call_for(base_id):
        if base_id != "kha":
            return prefixed

        def broken(messages):
            raise RuntimeError("boom")

        return broken

    made, dropped = style_variants(call_for, "vua")
    assert [v.id for v in made] == [f"vua-style-{s}" for s in STYLES]
    assert all(v.family == "style" and v.intro and len(v.answers) == 19 for v in made)
    made, dropped = style_variants(call_for, "kha")
    assert made == [] and {d["reason"] for d in dropped} == {"error:RuntimeError"}
    assert {d["style"] for d in dropped} == set(STYLES)


def test_build_no_llm_writes_rule_variants(tmp_path, monkeypatch):
    monkeypatch.setattr(build_mod, "_make_call", lambda *a, **k: (_ for _ in ()).throw(AssertionError("no LLM")))
    out = tmp_path / "variants.json"
    assert main(["--out", str(out), "--no-llm"]) == 0
    doc = json.loads(out.read_text(encoding="utf-8"))
    ids = [v["id"] for v in doc["variants"]]
    assert len(ids) == len(set(ids)) == 3 * 17 and doc["rewrite_model"] is None and doc["dropped"] == []
    variants = [Variant.model_validate(v) for v in doc["variants"]]
    assert {v.base_id for v in variants} == set(BASE_IDS)
    assert [v.answers for v in variants if v.id == "kha-base"] == [base_answers("kha")]


def test_rewrite_agent_settings_has_a_long_timeout():
    settings = load_settings()
    cfg = rewrite_agent_settings(settings)
    assert settings.agents[REWRITE_AGENT] is cfg
    assert cfg.timeout_s >= 120 and cfg.temperature == 0.7 and cfg.max_tokens == 6000
    assert cfg.first_token_timeout_s is None or cfg.first_token_timeout_s >= 30
    assert settings.for_agent("cv_analysis").timeout_s < 120  # the source agent is not changed


def test_rewrite_retries_a_failed_call_once():
    calls = []

    def flaky(messages):
        calls.append(1)
        if len(calls) == 1:
            raise LlmTimeout("slow")
        return prefixed(messages)

    new, reason = rewrite(flaky, ANS, "rut_re")
    assert reason == "ok_retry" and new is not None

    def down(messages):
        raise LlmTimeout("slow")

    assert rewrite(down, ANS, "rut_re") == (None, "error:LlmTimeout")


def test_style_variants_record_how_many_answers_passed_only_the_weak_check():
    made, _ = style_variants(lambda base: prefixed, "vua")
    answers = base_answers("vua")
    expected = sum(1 for o, n in zip(answers, made[0].answers) if content_check(o, n)[1])
    assert expected > 0 and all(v.meta["weak_checked"] == expected for v in made)
    assert all(0.9 <= v.meta["min_recall"] <= 1.0 for v in made)  # the weakest answer, to read first


def test_rewrite_rejects_an_answer_that_lost_its_explanation():
    long_answer = ("Dạ index mặc định là B-tree, nó giữ các khoá đã sắp xếp nên tìm kiếm là log n thay vì quét cả bảng. "
                   "Đổi lại ghi sẽ chậm hơn vì mỗi lần insert phải cập nhật index.")
    short = "Dạ em nghĩ là index mặc định chắc là B-tree, nên tìm kiếm là log n. Đổi lại ghi sẽ chậm hơn vì mỗi lần insert."
    assert rewrite(lambda m: Rewritten(answers=[short]), [long_answer], "tu_dem") == (None, "content")
