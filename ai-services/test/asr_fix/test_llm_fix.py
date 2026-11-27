"""Lớp 3: đề xuất của LLM chỉ được áp dụng khi đặt được, thuộc từ vựng và qua luật chống đổi nghĩa; mọi LLM là giả."""
import json

import pytest

from app.asr_fix import llm_fix
from app.asr_fix.fixer import AsrFixer
from app.asr_fix.llm_fix import (SYSTEM_PROMPT, LlmCorrector, LlmFix, LlmFixReply, build_llm_client, build_messages,
                                 validate_fixes)
from app.asr_fix.matcher import Suspect
from app.config import Settings
from app.contracts import AsrReplacement
from app.llm import AgentLlmSettings, LlmSettings, Price
from app.llm.client import LlmClient
from test.orchestrator.llm_fakes import fake_http, sse_chunks, sse_response


def test_llm_fixes_that_cannot_be_placed_are_dropped():
    text, vocab = "em dùng bản đồ để đọc dữ liệu", ["pandas"]
    fixes = [LlmFix(original="bản đồ", replacement="pandas"), LlmFix(original="bàn đồ", replacement="pandas"),
             LlmFix(original="em dùng bản đồ để đọc", replacement="pandas"), LlmFix(original="bản", replacement="pandas")]
    assert validate_fixes(text, fixes, vocab, vi_fixes=False) == [
        AsrReplacement(original="bản đồ", replacement="pandas", layer="llm")]
    assert validate_fixes("bản đồ và bản đồ", fixes[:1], vocab, vi_fixes=False) == []


def test_llm_fix_must_be_a_vocabulary_term_unless_vi_fixes():
    f = [LlmFix(original="giết các hàm", replacement="viết các hàm")]
    assert validate_fixes("em giết các hàm", f, ["Python"], vi_fixes=False) == []
    assert len(validate_fixes("em giết các hàm", f, ["Python"], vi_fixes=True)) == 1
    assert validate_fixes("em dùng Redis", [LlmFix(original="Redis", replacement="MySQL")], ["Redis"], vi_fixes=True) == []


def test_llm_cannot_touch_negation_or_numbers():
    vocab = ["Kafka", "Redis"]
    assert validate_fixes("em không dùng nó", [LlmFix(original="không dùng", replacement="Kafka")], vocab,
                          vi_fixes=False) == []
    assert validate_fixes("cache trong mười phút", [LlmFix(original="mười phút", replacement="Redis")], vocab,
                          vi_fixes=False) == []
    # vi_fixes không mở cửa cho phủ định / số
    assert validate_fixes("em không dùng nó", [LlmFix(original="không dùng", replacement="đang dùng")], vocab,
                          vi_fixes=True) == []


def test_llm_replacement_spelling_comes_from_the_vocabulary_and_matches_text_case():
    out = validate_fixes("Em dùng Phát A Pi", [LlmFix(original="phát a pi", replacement="fastapi")], ["FastAPI"],
                         vi_fixes=False)
    assert out == [AsrReplacement(original="Phát A Pi", replacement="FastAPI", layer="llm")]


def test_vi_fixes_rejects_latin_words_and_accepts_unaccented_syllables():
    f = [LlmFix(original="giết hàm", replacement="xay ham")]
    assert len(validate_fixes("em giết hàm", f, ["Python"], vi_fixes=True)) == 1
    g = [LlmFix(original="giết hàm", replacement="write ham")]
    assert validate_fixes("em giết hàm", g, ["Python"], vi_fixes=True) == []


def test_validate_reports_drop_codes():
    drops: list[str] = []
    fixes = [LlmFix(original="zzz", replacement="pandas"), LlmFix(original="bản đồ", replacement="numpy"),
             LlmFix(original="bản đồ", replacement="pandas"), LlmFix(original="đồ", replacement="pandas")]
    kept = validate_fixes("em dùng bản đồ", fixes, ["pandas"], vi_fixes=False, on_drop=drops.append)
    assert [k.replacement for k in kept] == ["pandas"]
    assert drops == ["not_placed", "not_vocab", "overlap"]


def _suspects():
    return [Suspect(span="bản đồ", term="pandas", score=0.7)]


def test_messages_carry_question_suspects_and_vocabulary():
    msgs = build_messages("em dùng bản đồ", suspects=_suspects(), vocabulary=["pandas", "Redis"],
                          question="Bạn xử lý dữ liệu thế nào?", earlier=["đoạn một", "đoạn hai", "đoạn ba"])
    assert [m["role"] for m in msgs] == ["system", "user"] and msgs[0]["content"] == SYSTEM_PROMPT
    body = json.loads(msgs[1]["content"])
    assert body == {"question": "Bạn xử lý dữ liệu thế nào?", "earlier": ["đoạn hai", "đoạn ba"],
                    "text": "em dùng bản đồ", "suspects": ["bản đồ"], "vocabulary": ["pandas", "Redis"]}


def test_system_prompt_states_the_hard_rules():
    for needle in ("3", "phủ định", "số", "từ vựng", "fixes"):
        assert needle in SYSTEM_PROMPT


def _client(tmp_path, answer: str, calls: list | None = None) -> LlmClient:
    def handler(request):
        if calls is not None:
            calls.append(json.loads(request.content))
        return sse_response(sse_chunks([answer], usage={"prompt_tokens": 100, "completion_tokens": 10, "total_tokens": 110}))

    settings = LlmSettings(
        agents={"asr_fix": AgentLlmSettings(base_url="https://x.example/v1", api_key_env="K", model="m",
                                            temperature=0.0, max_tokens=200, timeout_s=1.8, json_mode="object")},
        prices={"m": Price(input_per_m=1.0, output_per_m=1.0)}, budget_usd=1.0,
        log_path=str(tmp_path / "calls.jsonl"), log_content=False)
    return LlmClient(settings, http_client=fake_http(handler), env={"K": "secret"})


async def test_corrector_uses_structured_reply(tmp_path):
    calls: list = []
    client = _client(tmp_path, '{"fixes":[{"original":"bản đồ","replacement":"pandas","reason":"nghe nhầm"}]}', calls)
    corrector = LlmCorrector(client, interview_id="iv-1")
    out = await corrector.propose("em dùng bản đồ", suspects=_suspects(), vocabulary=["pandas"], question="", earlier=[])
    assert out == [AsrReplacement(original="bản đồ", replacement="pandas", layer="llm")]
    assert calls[0]["response_format"] == {"type": "json_object"} and calls[0]["model"] == "m"
    log = [json.loads(line) for line in (tmp_path / "calls.jsonl").read_text().splitlines()]
    assert log[0]["agent"] == "asr_fix" and log[0]["interview_id"] == "iv-1" and log[0]["request_messages"] is None
    assert corrector.proposed == 1 and corrector.accepted == 1 and not corrector.dropped


async def test_corrector_counts_dropped_proposals(tmp_path):
    client = _client(tmp_path, '{"fixes":[{"original":"đâu đó","replacement":"pandas"}]}')
    corrector = LlmCorrector(client)
    out = await corrector.propose("em dùng bản đồ", suspects=_suspects(), vocabulary=["pandas"], question="", earlier=[])
    assert out == [] and corrector.dropped == {"not_placed": 1}


async def test_corrector_in_the_fixer_applies_only_valid_fixes(tmp_path):
    client = _client(tmp_path, '{"fixes":[{"original":"bản đồ","replacement":"pandas"}]}')
    fixer = AsrFixer(corrector=LlmCorrector(client))
    await fixer.set_vocabulary(["pandas"])
    res = await fixer.fix("em xử lý bằng bản đồ trước")
    assert res.text == "em xử lý bằng pandas trước" and res.llm == "ok"
    assert [r.layer for r in res.segment.replacements] == ["llm"]


async def test_malformed_reply_is_an_error_not_a_fix(tmp_path):
    client = _client(tmp_path, "không phải json")
    fixer = AsrFixer(corrector=LlmCorrector(client))
    await fixer.set_vocabulary(["pandas"])
    res = await fixer.fix("em xử lý bằng bản đồ trước")
    assert res.text == "em xử lý bằng bản đồ trước" and res.llm == "error"


def test_reply_is_capped_at_five_fixes():
    with pytest.raises(ValueError):
        LlmFixReply(fixes=[LlmFix(original=f"a{i}", replacement="b") for i in range(6)])


def _settings(monkeypatch, **kw) -> Settings:
    """Settings without .env and without ASR_FIX_* from the process environment (a failing assert must not echo secrets)."""
    for name in list(__import__("os").environ):
        if name.upper().startswith("ASR_FIX_"):
            monkeypatch.delenv(name)
    return Settings(_env_file=None, **kw)


def test_no_model_means_no_corrector(monkeypatch):
    assert build_llm_client(_settings(monkeypatch, asr_fix_llm_model="")) is None


def test_settings_repr_never_shows_secrets(monkeypatch):
    fake = "FAKE-SECRET-VALUE-0123"
    secrets = {name: f"{fake}-{name}" for name in ("internal_service_key", "openai_api_key", "livekit_api_key",
                                                   "livekit_api_secret", "stt_api_key", "stt_vi_api_key", "kokoro_api_key",
                                                   "tts_vi_api_key")}
    text = repr(_settings(monkeypatch, **secrets)) + str(_settings(monkeypatch, **secrets))
    assert fake not in text
    # every field that looks like a secret is hidden
    for name, field in Settings.model_fields.items():
        if any(w in name for w in ("_key", "_secret", "_token", "password")) and "max_tokens" not in name and not name.endswith("_env"):
            assert field.repr is False, name


async def test_call_log_of_a_broken_reply_carries_no_candidate_words(tmp_path):
    six = ",".join(f'{{"original":"cụm bí mật {i}","replacement":"x"}}' for i in range(6))
    client = _client(tmp_path, '{"fixes":[' + six + "]}")
    corrector = LlmCorrector(client)
    with pytest.raises(Exception):
        await corrector.propose("em dùng bản đồ", suspects=_suspects(), vocabulary=["pandas"], question="", earlier=[])
    text = (tmp_path / "calls.jsonl").read_text(encoding="utf-8")
    assert "bí mật" not in text and "bản đồ" not in text
    rec = json.loads(text.splitlines()[0])
    assert rec["ok"] is False and rec["error_type"] == "LlmOutputError" and "bí mật" not in str(rec["error"])


def test_llm_defaults_keep_layer_3_off(monkeypatch):
    s = _settings(monkeypatch)
    assert s.asr_fix_llm_model == "" and s.asr_fix_vi_fixes is False
    assert s.asr_fix_llm_base_url == "https://api.groq.com/openai/v1" and s.asr_fix_llm_api_key_env == "STT_VI_API_KEY"
    assert s.asr_fix_llm_json_mode == "object" and s.asr_fix_llm_timeout_s == 0.8
    assert (s.asr_fix_llm_price_in_per_m, s.asr_fix_llm_price_out_per_m, s.asr_fix_llm_budget_usd) == (1.0, 1.0, 0.05)


def test_build_llm_client_uses_the_settings(monkeypatch):
    s = _settings(monkeypatch, asr_fix_llm_model="m1", asr_fix_llm_base_url="https://b.example/v1", asr_fix_llm_api_key_env="MY_KEY",
                 asr_fix_llm_timeout_s=0.5, asr_fix_llm_price_in_per_m=0.1, asr_fix_llm_price_out_per_m=0.2,
                 asr_fix_llm_budget_usd=0.01, asr_fix_llm_extra_body={"reasoning_effort": "low"})
    client = build_llm_client(s, env={})
    cfg = client.settings.for_agent("asr_fix")
    assert (cfg.base_url, cfg.api_key_env, cfg.model, cfg.temperature, cfg.max_tokens) == (
        "https://b.example/v1", "MY_KEY", "m1", 0.0, 200)
    assert cfg.timeout_s == 1.5 and cfg.json_mode == "object" and cfg.extra_body == {"reasoning_effort": "low"}
    assert client.settings.prices["m1"] == Price(input_per_m=0.1, output_per_m=0.2)
    assert client.settings.budget_usd == 0.01 and client.settings.log_content is False


def test_module_exports_only_what_agent_needs():
    assert callable(llm_fix.build_llm_client) and callable(llm_fix.LlmCorrector)
