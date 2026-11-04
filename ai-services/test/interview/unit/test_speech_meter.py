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
