"""Candidate words never reach a log line: LiveKit's own records carry them in ``extra``."""

import logging

import pytest

from app.agents.interview import log_redact
from app.agents.interview.log_redact import CandidateWordsFilter, install_log_redaction

LIVEKIT = "livekit.agents"


def _record(**extra) -> logging.LogRecord:
    rec = logging.LogRecord("livekit.agents", logging.WARNING, __file__, 1, "a message", (), None)
    for key, value in extra.items():
        setattr(rec, key, value)
    return rec


@pytest.mark.parametrize("attr", ["interim_transcript", "user_input", "user_transcript"])
def test_each_attribute_is_redacted_to_its_length(attr):
    rec = _record(**{attr: "em dùng chỉ mục"})
    assert CandidateWordsFilter().filter(rec) is True  # the record is never dropped
    assert getattr(rec, attr) == "<redacted 15 chars>"


def test_empty_string_is_redacted_too():
    rec = _record(user_input="")
    CandidateWordsFilter().filter(rec)
    assert rec.user_input == "<redacted 0 chars>"


def test_non_str_and_missing_attributes_are_untouched():
    rec = _record(user_input=None, user_transcript=42, language="vi", transcript_timeout=0.5)
    CandidateWordsFilter().filter(rec)
    assert rec.user_input is None and rec.user_transcript == 42
    assert not hasattr(rec, "interim_transcript")
    assert rec.language == "vi" and rec.transcript_timeout == 0.5  # codes and counts stay


def test_message_and_level_are_unchanged():
    rec = _record(user_input="secret words")
    CandidateWordsFilter().filter(rec)
    assert rec.getMessage() == "a message" and rec.levelno == logging.WARNING


def test_a_record_filtered_twice_keeps_the_real_length():
    rec = _record(user_input="12345678901234567890")
    CandidateWordsFilter().filter(rec)
    CandidateWordsFilter().filter(rec)  # e.g. once on the logger, once on a handler
    assert rec.user_input == "<redacted 20 chars>"


def _item_record(msg: str, **extra) -> logging.LogRecord:
    rec = logging.LogRecord("livekit.agents", logging.DEBUG, __file__, 1, msg, (), None)
    for key, value in extra.items():
        setattr(rec, key, value)
    return rec


@pytest.mark.parametrize("role", ["user", "assistant"])
def test_conversation_item_added_text_is_redacted_for_every_role(role):
    rec = _item_record("conversation_item_added", role=role, text="em dùng chỉ mục")
    assert CandidateWordsFilter().filter(rec) is True
    assert rec.text == "<redacted 15 chars>"
    assert rec.role == role  # the role is a code, it stays


def test_text_on_other_records_is_untouched():
    rec = _item_record("some other record", text="keep me")
    CandidateWordsFilter().filter(rec)
    assert rec.text == "keep me"


class _Capture(logging.Handler):
    def __init__(self) -> None:
        super().__init__(logging.DEBUG)
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)


@pytest.fixture
def wired():
    """A capture handler on the root logger, as LiveKit's setup does; undone after the test."""
    root, lk = logging.getLogger(), logging.getLogger(LIVEKIT)
    cap = _Capture()
    root.addHandler(cap)
    old_level = lk.level
    lk.setLevel(logging.DEBUG)
    yield cap
    lk.setLevel(old_level)
    root.removeHandler(cap)
    for target in (lk, cap, *root.handlers):
        for flt in [f for f in target.filters if isinstance(f, CandidateWordsFilter)]:
            target.removeFilter(flt)


def test_install_twice_adds_the_filter_once(wired):
    install_log_redaction()
    install_log_redaction()
    lk = logging.getLogger(LIVEKIT)
    assert sum(isinstance(f, CandidateWordsFilter) for f in lk.filters) == 1
    assert sum(isinstance(f, CandidateWordsFilter) for f in wired.filters) == 1


def test_a_record_on_the_livekit_logger_itself_is_redacted(wired):
    # the real emit sites (audio_recognition, agent_activity) use this very logger object
    install_log_redaction()
    logging.getLogger(LIVEKIT).warning("final transcript not received after timeout",
                                       extra={"interim_transcript": "em nghĩ là"})
    assert [r.interim_transcript for r in wired.records] == ["<redacted 10 chars>"]


def test_a_record_on_a_child_logger_is_redacted_too(wired):
    # a logger-level filter does not see child-logger records: the handler-level one must
    install_log_redaction()
    logging.getLogger("livekit.agents.voice").debug("received user transcript",
                                                    extra={"user_transcript": "xin chào"})
    assert [r.user_transcript for r in wired.records] == ["<redacted 8 chars>"]


def test_child_logger_record_would_leak_without_a_handler_filter(wired):
    # guards the finding above: the logger-level filter alone really misses child loggers
    logging.getLogger(LIVEKIT).addFilter(CandidateWordsFilter())
    logging.getLogger("livekit.agents.voice").warning("x", extra={"user_input": "xin chào"})
    assert [r.user_input for r in wired.records] == ["xin chào"]


def test_module_exposes_the_attribute_names():
    assert set(log_redact.REDACTED_ATTRS) == {"interim_transcript", "user_input", "user_transcript"}
