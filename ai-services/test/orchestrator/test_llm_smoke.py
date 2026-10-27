"""The smoke command: numbers on success, instructions when the key is missing."""

from app.llm.budget import Budget
from app.llm.calllog import CallLogger
from app.llm.client import LlmClient
from app.llm.settings import AgentLlmSettings, LlmSettings, Price
from app.llm.smoke import main
from test.orchestrator.llm_fakes import fake_http, sse_chunks, sse_response

ANSWER = '{"move":"làm rõ","question":"Bạn đặt index trên cột nào?"}'
USAGE = {"prompt_tokens": 120, "completion_tokens": 20, "total_tokens": 140,
         "cost": 0.00002}


def make_client(tmp_path, env):
    log = tmp_path / "calls.jsonl"
    settings = LlmSettings(
        agents={"interview": AgentLlmSettings(
            base_url="https://a.example.test/v1", api_key_env="TEST_KEY",
            model="m", max_tokens=100,
        )},
        prices={"m": Price(input_per_m=0.2, output_per_m=0.4)},
        budget_usd=5.0,
        log_path=str(log),
    )
    handler = lambda request: sse_response(sse_chunks([ANSWER], USAGE))
    return LlmClient(
        settings, Budget(5.0), CallLogger(log, True),
        http_client=fake_http(handler), env=env,
    )


def test_smoke_prints_numbers_with_a_fake_provider(tmp_path):
    lines: list[str] = []
    client = make_client(tmp_path, {"TEST_KEY": "k"})
    code = main(["--agent", "interview"], client=client, out=lines.append)
    assert code == 0
    (line,) = [s for s in lines if "interview" in s and "USD" in s]
    assert "tokens_in=120" in line and "tokens_out=20" in line
    assert "cost=0.000020 USD (provider)" in line


def test_smoke_explains_how_to_add_the_key(tmp_path):
    lines: list[str] = []
    client = make_client(tmp_path, {})
    code = main(["--agent", "interview"], client=client, out=lines.append)
    assert code == 2
    text = "\n".join(lines)
    assert ".env" in text
    assert "TEST_KEY" in text
