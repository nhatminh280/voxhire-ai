"""HR live-question helpers: polish into the session language, transcribe."""

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.agents.hr_assist import agent as hr_agent
from app.main import app
from app.schemas.hr_assist import PolishRequest


class _FakeCompletions:
    def __init__(self, content: str | Exception) -> None:
        self.content = content
        self.calls: list[dict] = []

    async def create(self, **kwargs):
        self.calls.append(kwargs)
        if isinstance(self.content, Exception):
            raise self.content
        message = SimpleNamespace(content=self.content)
        return SimpleNamespace(choices=[SimpleNamespace(message=message)])


def _patch_llm(monkeypatch, content):
    completions = _FakeCompletions(content)
    client = SimpleNamespace(chat=SimpleNamespace(completions=completions))
    monkeypatch.setattr(hr_agent, "get_raw_async_client", lambda purpose: client)
    monkeypatch.setattr(hr_agent, "get_model_id", lambda purpose: "m")
    monkeypatch.setattr(hr_agent, "get_chat_options", lambda purpose: {"temperature": 0.2})
    monkeypatch.setattr(hr_agent, "postprocess_response", lambda purpose, r: r)
    return completions


async def test_polish_writes_the_question_in_the_session_language(monkeypatch):
    calls = _patch_llm(monkeypatch, '```json\n{"question": "Bạn xử lý xung đột trong nhóm thế nào?", "duplicate_of": null}\n```')
    out = await hr_agent.polish_question(PolishRequest(
        language="vi-VN", text="  uh how do you   handle conflict in a team ",
        existing=["Bạn tối ưu truy vấn chậm thế nào?"],
    ))
    assert out.question == "Bạn xử lý xung đột trong nhóm thế nào?"
    assert out.original == "uh how do you handle conflict in a team"
    assert out.language == "vi" and out.polished and out.duplicate_of is None
    prompt = calls.calls[0]["messages"][0]["content"]
    assert "ONLY in Vietnamese" in prompt and "1. Bạn tối ưu truy vấn chậm thế nào?" in prompt


async def test_polish_reports_a_duplicate_of_an_existing_question(monkeypatch):
    _patch_llm(monkeypatch, '{"question": "How do you speed up a slow query?", "duplicate_of": 2}')
    out = await hr_agent.polish_question(PolishRequest(
        language="en", text="slow query speed up", existing=["Why us?", "How do you speed up a slow query?"],
    ))
    assert out.duplicate_of == 2


async def test_polish_ignores_an_out_of_range_duplicate_index(monkeypatch):
    _patch_llm(monkeypatch, '{"question": "Why us?", "duplicate_of": 9}')
    out = await hr_agent.polish_question(PolishRequest(language="en", text="why us", existing=["why US?"]))
    assert out.duplicate_of == 1  # falls back to the exact-text check


@pytest.mark.parametrize("content", [RuntimeError("gateway down"), "not json", '{"question": ""}'])
async def test_polish_falls_back_to_the_hr_text(monkeypatch, content):
    _patch_llm(monkeypatch, content)
    out = await hr_agent.polish_question(PolishRequest(language="en", text=" Why   us? ", existing=["why us?"]))
    assert out.question == "Why us?" and out.polished is False and out.duplicate_of == 1


def test_polish_route_and_transcribe_route(monkeypatch):
    _patch_llm(monkeypatch, '{"question": "Why this team?", "duplicate_of": null}')
    seen = {}

    async def fake_transcribe(audio, filename, content_type, language):
        seen.update(audio=audio, language=language)
        return "why this team"

    monkeypatch.setattr("app.api.hr_assist_router.transcribe", fake_transcribe)
    with TestClient(app) as client:
        r = client.post("/api/v1/hr-assist/polish", json={"language": "fr", "text": "why this team"})
        assert r.status_code == 200 and r.json()["language"] == "en"  # never a third language
        r = client.post("/api/v1/hr-assist/transcribe", data={"language": "vi"},
                        files={"file": ("q.webm", b"\x1a\x45", "audio/webm")})
        assert r.status_code == 200 and r.json() == {"text": "why this team", "language": "vi"}
        assert seen == {"audio": b"\x1a\x45", "language": "vi"}
        r = client.post("/api/v1/hr-assist/transcribe", data={"language": "en"},
                        files={"file": ("q.webm", b"", "audio/webm")})
        assert r.status_code == 422


def test_transcribe_route_maps_an_stt_failure_to_502(monkeypatch):
    async def broken(*_a):
        raise RuntimeError("whisper down")

    monkeypatch.setattr("app.api.hr_assist_router.transcribe", broken)
    with TestClient(app) as client:
        r = client.post("/api/v1/hr-assist/transcribe", data={"language": "en"},
                        files={"file": ("q.webm", b"abc", "audio/webm")})
    assert r.status_code == 502


async def test_transcribe_uses_the_session_language_endpoint(monkeypatch):
    captured = {}

    class _Audio:
        class transcriptions:  # noqa: N801 - mirrors the SDK attribute
            @staticmethod
            async def create(**kwargs):
                captured.update(kwargs)
                return SimpleNamespace(text="  Bạn  có  thể đi làm khi nào ")

    class _Client:
        def __init__(self, **kwargs):
            captured["client"] = kwargs
            self.audio = _Audio()

    monkeypatch.setattr(hr_agent, "AsyncOpenAI", _Client)
    monkeypatch.setattr(hr_agent.settings, "stt_vi_base_url", "http://whisper:8000/v1")
    monkeypatch.setattr(hr_agent.settings, "stt_vi_model", "whisper-vi")
    text = await hr_agent.transcribe(b"xx", "q.webm", "audio/webm", "vi-VN")
    assert text == "Bạn có thể đi làm khi nào"
    assert captured["client"]["base_url"] == "http://whisper:8000/v1"
    assert captured["model"] == "whisper-vi" and captured["language"] == "vi"
