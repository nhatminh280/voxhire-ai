"""tts_cache keys and gates (task 3.14), without a database."""

from types import SimpleNamespace

import pytest

from app.services import tts_cache


def _case(mode="ai_led", structure=None, audio=None):
    return SimpleNamespace(active_session=SimpleNamespace(mode=mode, structure=structure, audio=audio))


QA = {"phases": [{"id": "qa", "kind": "qa", "refs": {"question_set": "x@1"}}]}


def test_a_key_depends_on_voice_and_text_only():
    a = tts_cache.key_for("vi", "vi:tts-1:main", "Câu hỏi?")
    assert a == tts_cache.key_for("vi", "vi:tts-1:main", "  Câu hỏi?  ")
    assert a != tts_cache.key_for("vi", "vi:tts-1:other", "Câu hỏi?")
    assert tts_cache.is_audio_key(a)


@pytest.mark.parametrize("key", ["recordings/a.wav", "tts/fr/abc.wav", "tts/vi/../x.wav",
                                 "tts/vi/a/b.wav", "tts/vi/abc.mp3"])
def test_only_cache_files_are_audio_keys(key):
    assert not tts_cache.is_audio_key(key)


def test_only_ai_led_sessions_with_a_spoken_question_set_need_audio():
    assert tts_cache.needs_audio(_case(structure=QA))
    assert not tts_cache.needs_audio(_case(mode="human_led", structure=QA))
    assert not tts_cache.needs_audio(_case(structure=None))
    coding = {"phases": [{"id": "c", "kind": "coding", "refs": {"problems": ["p@1"]}}]}
    assert not tts_cache.needs_audio(_case(structure=coding))


@pytest.mark.parametrize("audio,ok", [
    (None, True), ({"status": "ready"}, True), ({"status": "pending"}, False),
    ({"status": "failed"}, False), ({"status": "failed", "forced": True}, True),
])
def test_a_session_starts_when_its_audio_is_ready_or_hr_forced_it(audio, ok):
    assert tts_cache.ready(_case(audio=audio)) is ok


def test_the_snapshot_key_of_a_text_comes_from_the_session_state():
    voice = "en:tts-1:af_bella"
    audio = {"voice": voice, "keys": {tts_cache.digest(voice, "Q1?"): "tts/en/k.wav"}}
    assert tts_cache.audio_key_for(audio, "Q1?") == "tts/en/k.wav"
    assert tts_cache.audio_key_for(audio, "Q2?") is None
    assert tts_cache.audio_key_for(None, "Q1?") is None
