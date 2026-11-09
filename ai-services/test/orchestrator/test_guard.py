"""Guard runner: hard rules first, then one LLM check (no network)."""

import json
import time

import httpx
import pytest

from app.agents.interview_core.guard import F1_WAIVED_MOVES, GuardOutcome, GuardVerdict, run_guard
from app.agents.interview_core.prompts import load_guard_prompt
from app.llm.budget import Budget
from app.llm.client import LlmClient
from app.llm.errors import LlmBudgetExceeded, LlmConfigError
from app.llm.settings import AgentLlmSettings, LlmSettings, Price
from app.orchestrator.config import InterviewRules
from test.orchestrator.llm_fakes import fake_http, sse_chunks, sse_response

GOOD = "Bạn đặt index trên cột nào để truy vấn nhanh hơn?"
MOVE = "làm rõ"
ALLOWED = ("làm rõ", "đào sâu")
USAGE = {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120}


def make_client(handler, budget_usd=5.0, env=None, **agent):
    settings = LlmSettings(
        agents={
            "guard": AgentLlmSettings(
                base_url="https://a.example.test/v1",
                api_key_env="TEST_KEY",
                model="m",
                max_tokens=100,
                **agent,
            )
        },
        prices={"m": Price(input_per_m=0.2, output_per_m=0.4)},
        budget_usd=budget_usd,
    )
    return LlmClient(
        settings,
        Budget(budget_usd),
        http_client=fake_http(handler),
        env={"TEST_KEY": "k"} if env is None else env,
    )


def reply(text):
    return lambda request: sse_response(sse_chunks([text], USAGE))


def guard(client, text=GOOD):
    return run_guard(
        text, MOVE, ALLOWED, [], "Ngữ cảnh", client, InterviewRules(), "iv1"
    )


def test_hard_rule_short_circuits_llm():
    requests = []

    def handler(request):
        requests.append(request)
        return sse_response(sse_chunks(['{"ok": true}'], USAGE))

    out = guard(make_client(handler), "Bạn kể về dự án? Và vai trò?")
    assert requests == []
    assert out.ok is False
    assert "not_one_question" in out.reasons
    assert out.called_llm is False


def test_llm_blocks_with_types():
    client = make_client(reply(
        '{"ok": false, "types": ["F5"], "reason": "Câu lộ đáp án."}'
    ))
    out = guard(client)
    assert out.ok is False
    assert out.reasons == ["llm:F5"]
    assert out.llm_reason == "Câu lộ đáp án."
    assert out.called_llm is True
    assert out.call_id
    assert out.latency_s is not None


def test_llm_ok_passes():
    out = guard(make_client(reply('{"ok": true}')))
    assert out.ok is True and out.reasons == []
    assert out.called_llm is True


def test_llm_transport_error_falls_back_to_rules():
    def handler(request):
        return httpx.Response(500, text="boom")

    out = guard(make_client(handler))
    assert out.ok is True
    assert out.reasons == []
    assert out.error.startswith("LlmTransportError")


def test_budget_exceeded_is_raised():
    client = make_client(reply('{"ok": true}'), budget_usd=0.0)
    with pytest.raises(LlmBudgetExceeded):
        guard(client)


def test_no_client_means_rules_only():
    out = guard(None)
    assert out == GuardOutcome(ok=True, reasons=[])
    bad = guard(None, "Bạn kể về dự án? Và vai trò?")
    assert bad.ok is False and bad.called_llm is False


def test_verdict_defaults():
    assert GuardVerdict(ok=True).types == []


def test_request_payload_has_prompt_and_context():
    seen = []

    def handler(request):
        seen.append(json.loads(request.content))
        return sse_response(sse_chunks(['{"ok": true}'], USAGE))

    guard(make_client(handler))
    system, user = seen[0]["messages"]
    assert system == {"role": "system", "content": load_guard_prompt("v1")}
    assert user == {
        "role": "user",
        "content": f'Ngữ cảnh\n\nCâu agent định nói (nước đi {MOVE}): "{GOOD}"',
    }


def test_llm_not_ok_without_types_still_blocks():
    out = guard(make_client(reply('{"ok": false, "reason": "Không rõ."}')))
    assert out.ok is False
    assert out.reasons == ["llm"]
    assert out.llm_reason == "Không rõ."


def test_llm_ok_with_types_passes_but_keeps_trace():
    out = guard(make_client(reply(
        '{"ok": true, "types": ["F5"], "reason": "Hơi gợi ý."}'
    )))
    assert out.ok is True and out.reasons == []
    assert "F5" in out.llm_reason and "Hơi gợi ý." in out.llm_reason


def test_llm_bad_json_fails_open_with_record():
    out = guard(make_client(reply("không phải json")))
    assert out.ok is True and out.reasons == []
    assert out.error.startswith("LlmOutputError")
    assert out.called_llm is True
    assert out.call_id and out.latency_s is not None


def test_llm_timeout_fails_open_with_record():
    def handler(request):
        time.sleep(0.3)
        return sse_response(sse_chunks(['{"ok": true}'], USAGE))

    out = guard(make_client(handler, timeout_s=0.1))
    assert out.ok is True
    assert out.error.startswith("LlmTimeout")
    assert out.called_llm is True
    assert out.call_id and out.latency_s is not None


def test_missing_api_key_is_raised():
    client = make_client(reply('{"ok": true}'), env={})
    with pytest.raises(LlmConfigError):
        guard(client)


def test_prompt_keeps_cv_and_jd_clarifications():
    prompt = load_guard_prompt("v1")
    assert "CV của bạn có ghi" in prompt
    assert "JD có ghi" in prompt


@pytest.mark.parametrize("move", sorted(F1_WAIVED_MOVES))
def test_f1_alone_is_waived_for_restating_moves(move):
    client = make_client(reply('{"ok": false, "types": ["F1"], "reason": "Hỏi lặp."}'))
    out = run_guard(GOOD, move, (move,), [], "Ngữ cảnh", client, InterviewRules(), "iv1")
    assert out.ok is True and out.reasons == [] and out.called_llm is True
    assert "F1" in out.llm_reason and move in out.llm_reason and out.call_id


def test_f1_still_blocks_other_moves():
    client = make_client(reply('{"ok": false, "types": ["F1"], "reason": "Hỏi lặp."}'))
    out = run_guard(GOOD, "dig", ("dig",), [], "Ngữ cảnh", client, InterviewRules(), "iv1")
    assert out.ok is False and out.reasons == ["llm:F1"]


def test_f1_with_another_type_still_blocks():
    client = make_client(reply('{"ok": false, "types": ["F1", "F5"], "reason": "Lặp và lộ đáp án."}'))
    out = run_guard(GOOD, "nudge", ("nudge",), [], "Ngữ cảnh", client, InterviewRules(), "iv1")
    assert out.ok is False and out.reasons == ["llm:F1", "llm:F5"]


def test_f1_waiver_is_logged_without_text(caplog):
    client = make_client(reply('{"ok": false, "types": ["F1"], "reason": "Hỏi lặp."}'))
    with caplog.at_level("INFO"):
        run_guard(GOOD, "nudge", ("nudge",), [], "Ngữ cảnh", client, InterviewRules(), "iv1")
    msgs = [r.getMessage() for r in caplog.records]
    assert "interview iv1: guard F1 waived for move nudge" in msgs
    assert not any(GOOD in m for m in msgs)


def test_f1_is_waived_for_lower(caplog):
    # lower hỏi lại câu chưa trả lời bằng cách dễ hơn nên F1 luôn đúng (buổi 23a08690)
    client = make_client(reply('{"ok": false, "types": ["F1"], "reason": "Hỏi lặp."}'))
    with caplog.at_level("INFO"):
        out = run_guard(GOOD, "lower", ("lower",), [], "Ngữ cảnh", client, InterviewRules(), "iv1")
    assert out.ok is True and out.reasons == []
    assert "interview iv1: guard F1 waived for move lower" in [r.getMessage() for r in caplog.records]


def test_lower_with_another_type_is_still_blocked():
    client = make_client(reply('{"ok": false, "types": ["F1", "F3"], "reason": "Lặp và sai."}'))
    out = run_guard(GOOD, "lower", ("lower",), [], "Ngữ cảnh", client, InterviewRules(), "iv1")
    assert out.ok is False and out.reasons == ["llm:F1", "llm:F3"]
