"""Keep candidate speech out of the logs.

Project rule: logs carry codes and counts, never what the candidate said. LiveKit's own
records break it: its ``extra`` carries the transcript (``interim_transcript`` on a commit
timeout, ``user_input`` on "skipping reply to user input", ``user_transcript`` on the DEBUG
"received user transcript"), and both its JSON and colored formatters print ``extra``. Its DEBUG
"conversation_item_added" record carries the whole chat item as ``text`` (both roles).
"""

import logging

LIVEKIT_LOGGER = "livekit.agents"
REDACTED_ATTRS = ("interim_transcript", "user_input", "user_transcript")
ITEM_RECORD = "conversation_item_added"  # LiveKit's DEBUG record per chat item: ``text`` is the words
ITEM_ATTR = "text"  # redacted on that record only: other records may use ``text`` for something else
_DONE = "_candidate_words_redacted"  # set once a record is handled: a second pass must not re-measure


class CandidateWordsFilter(logging.Filter):
    """Replace the candidate's words in a record's ``extra`` with a length marker.

    Never drops a record and never touches its message or level.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        if record.__dict__.get(_DONE):
            return True
        for name in REDACTED_ATTRS:
            value = record.__dict__.get(name)
            if isinstance(value, str):
                setattr(record, name, f"<redacted {len(value)} chars>")
        if record.msg == ITEM_RECORD:
            value = record.__dict__.get(ITEM_ATTR)
            if isinstance(value, str):
                setattr(record, ITEM_ATTR, f"<redacted {len(value)} chars>")
        setattr(record, _DONE, True)
        return True


def _add_once(target: logging.Filterer) -> None:
    if not any(isinstance(f, CandidateWordsFilter) for f in target.filters):
        target.addFilter(CandidateWordsFilter())


def install_log_redaction(logger_name: str = LIVEKIT_LOGGER) -> None:
    """Redact candidate words from LiveKit's log records. Safe to call again.

    LiveKit's emit sites all log on the ``livekit.agents`` logger object itself, so a filter on
    it covers them whatever handlers exist, and runs before any handler. A logger-level filter
    does NOT see records created on child loggers (``livekit.agents.*``) that propagate up, so
    the handlers on the chain (the logger and its ancestors, as set up by LiveKit) get the same
    filter, which is what such records pass through.
    """
    logger = logging.getLogger(logger_name)
    _add_once(logger)
    node: logging.Logger | None = logger
    while node is not None:
        for handler in node.handlers:
            _add_once(handler)
        node = node.parent if node.propagate else None
