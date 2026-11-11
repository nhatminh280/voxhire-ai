"""The shared VoxHire log format (app/log_setup.py)."""

import io
import json
import logging
from pathlib import Path

import pytest

from app import log_setup

REPO = Path(__file__).resolve().parents[3]


@pytest.fixture
def capture():
    """Route the root logger into a buffer with the VoxHire formatter."""
    log_setup.set_service("test-svc")
    buf = io.StringIO()
    handler = logging.StreamHandler(buf)
    handler.setFormatter(log_setup.JsonFormatter())
    root = logging.getLogger()
    old_handlers, old_level = root.handlers[:], root.level
    root.handlers[:] = [handler]
    root.setLevel(logging.DEBUG)
    try:
        yield lambda: [json.loads(line) for line in buf.getvalue().splitlines()]
    finally:
        root.handlers[:] = old_handlers
        root.setLevel(old_level)


def test_line_shape(capture):
    logging.getLogger("app.x").warning("Upload failed for %s", "cv.pdf", extra={"bucket": "cvs"})
    (line,) = capture()
    assert line["level"] == "WARNING"
    assert line["service"] == "test-svc"
    assert line["name"] == "app.x"
    assert line["message"] == "Upload failed for cv.pdf"
    assert line["bucket"] == "cvs"
    assert line["timestamp"][10] == "T" and line["timestamp"][-6] in "+-"
    assert "interview_id" not in line


def test_interview_id_from_context(capture):
    token = log_setup.interview_id_var.set("6f1c0000-0000-0000-0000-000000000001")
    try:
        logging.getLogger("app.x").info("Candidate joined")
    finally:
        log_setup.interview_id_var.reset(token)
    logging.getLogger("app.x").info("No interview here")
    first, second = capture()
    assert first["interview_id"] == "6f1c0000-0000-0000-0000-000000000001"
    assert "interview_id" not in second


def test_exception_goes_to_exc_info(capture):
    try:
        raise ValueError("boom")
    except ValueError:
        logging.getLogger("app.x").exception("Report generation failed")
    (line,) = capture()
    assert line["level"] == "ERROR"
    assert line["message"] == "Report generation failed"
    assert "ValueError: boom" in line["exc_info"]


def test_forwarded_record_keeps_message_clean(capture):
    """A LiveKit job-process record arrives with the traceback appended to its
    message and only exc_text set."""
    rec = logging.LogRecord("interview-agent", logging.ERROR, __file__, 1,
                            "Turn failed\nTraceback (most recent call last):\n  X", None, None)
    rec.exc_text = "Traceback (most recent call last):\n  X"
    logging.getLogger().handle(rec)
    (line,) = capture()
    assert line["message"] == "Turn failed"
    assert line["exc_info"].startswith("Traceback")


def _access(capture, path, status):
    lg = logging.getLogger("uvicorn.access")
    f = log_setup._AccessLog()
    lg.addFilter(f)
    try:
        lg.info('%s - "%s %s HTTP/%s" %d', "10.0.0.1:5", "GET", path, "1.1", status)
    finally:
        lg.removeFilter(f)
    return capture()


def test_access_line_structured_and_token_free(capture):
    iid = "4fc5debb-2f6b-4d2f-8a10-654217697457"
    (line,) = _access(capture, f"/api/v1/interviews/{iid}/join-token?t=SECRET", 200)
    assert line["message"] == f"GET /api/v1/interviews/{iid}/join-token 200"
    assert line["http_status"] == 200 and line["http_method"] == "GET"
    assert line["interview_id"] == iid
    assert "SECRET" not in json.dumps(line)


@pytest.mark.parametrize("status,level", [(404, "WARNING"), (502, "ERROR"), (201, "INFO")])
def test_access_level_follows_status(capture, status, level):
    (line,) = _access(capture, "/api/v1/x", status)
    assert line["level"] == level


def test_health_probes_are_not_logged(capture):
    assert _access(capture, "/health", 200) == []


def test_the_three_copies_are_identical():
    copies = [
        REPO / "backend/app/common/log_setup.py",
        REPO / "ai-services/app/log_setup.py",
        REPO / "tts-vi/log_setup.py",
    ]
    texts = {p.read_text() for p in copies}
    assert len(texts) == 1, "log_setup.py copies drifted — keep them identical"


def test_extra_interview_id_is_allowed_and_wins(capture):
    """The factory's stamp must not collide with extra={"interview_id": ...}
    (logging raises KeyError when extra overwrites a record attribute)."""
    token = log_setup.interview_id_var.set("ctx-id")
    try:
        logging.getLogger("app.x").info("Effect", extra={"interview_id": "explicit-id"})
    finally:
        log_setup.interview_id_var.reset(token)
    (line,) = capture()
    assert line["interview_id"] == "explicit-id"
    assert not any(k.startswith("_ctx") for k in line)
