"""SpeechMeter: log lines for VAD segment length, STT latency and empty STT (lengths only)."""

from app.agents.interview.speech_meter import SpeechMeter


def test_segment_and_final_are_measured():
    m = SpeechMeter(clock=iter([0.0, 1.2, 2.0]).__next__)
    assert m.start() is None and m.end() == "vad segment: 1.20 s"
    assert m.final(14) == "stt final: 14 chars, 0.80 s after end of speech"


def test_segment_without_final_is_reported_empty():
    m = SpeechMeter(clock=iter([0.0, 0.5, 3.0]).__next__)
    m.start()
    m.end()
    assert m.start() == "stt empty: no transcript for a 0.50 s segment"


def test_close_reports_a_pending_empty_segment():
    m = SpeechMeter(clock=iter([0.0, 0.5]).__next__)
    m.start()
    m.end()
    assert m.close() == "stt empty: no transcript for a 0.50 s segment"
    assert m.close() is None


def test_final_without_end_has_no_latency():
    m = SpeechMeter(clock=iter([]).__next__)
    assert m.final(5) == "stt final: 5 chars"


def test_final_clears_pending_so_nothing_is_reported_empty():
    m = SpeechMeter(clock=iter([0.0, 1.0, 1.5, 4.0]).__next__)
    m.start()
    m.end()
    m.final(3)
    assert m.start() is None
    assert m.close() is None


def test_end_without_start_is_ignored():
    m = SpeechMeter(clock=iter([]).__next__)
    assert m.end() is None


def test_on_empty_fires_on_start_after_an_empty_segment():
    calls = []
    m = SpeechMeter(clock=iter([0.0, 0.5, 3.0]).__next__, on_empty=lambda: calls.append(1))
    m.start()
    m.end()
    assert calls == []  # not yet: a final could still come
    m.start()
    assert calls == [1]


def test_on_empty_fires_on_close_once():
    calls = []
    m = SpeechMeter(clock=iter([0.0, 0.5]).__next__, on_empty=lambda: calls.append(1))
    m.start()
    m.end()
    m.close()
    m.close()
    assert calls == [1]


def test_on_empty_not_fired_after_a_final():
    calls = []
    m = SpeechMeter(clock=iter([0.0, 1.0, 1.5, 4.0]).__next__, on_empty=lambda: calls.append(1))
    m.start()
    m.end()
    m.final(3)
    m.start()
    m.close()
    assert calls == []


def test_a_failing_on_empty_hook_does_not_break_the_meter(caplog):
    def boom() -> None:
        raise RuntimeError("x")

    m = SpeechMeter(clock=iter([0.0, 0.5, 3.0]).__next__, on_empty=boom)
    m.start()
    m.end()
    assert m.start() == "stt empty: no transcript for a 0.50 s segment"
    assert "on_empty hook failed: RuntimeError: x" in caplog.text
