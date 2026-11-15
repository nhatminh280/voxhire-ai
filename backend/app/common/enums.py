from enum import StrEnum


class InterviewStatus(StrEnum):
    """Lifecycle of an interview session."""

    DRAFT = "draft"              # record created, background planning running (review-before-link)
    CREATED = "created"          # record created, plan + link generated
    SCHEDULED = "scheduled"      # waiting for the scheduled start time
    IN_PROGRESS = "in_progress"  # candidate has joined the room
    EVALUATING = "evaluating"    # interview ended, inspector agent running in background
    COMPLETED = "completed"      # report generated and saved
    FAILED = "failed"            # something went wrong during setup
    CANCELED = "canceled"        # slot expired without anyone joining


class SessionType(StrEnum):
    """Pipeline stage of a session (SOW-01 §3.2, 00 §2b)."""

    OA = "oa"                # on-screen test (quiz + coding), timed, no interviewer
    SCREENING = "screening"  # QA + behavioral, AI-led or human-led
    TECHNICAL = "technical"  # human interviewer, talk + live coding


class SessionMode(StrEnum):
    """Who runs the session."""

    PROCTORED = "proctored"  # nobody asks; the AI only proctors (OA)
    AI_LED = "ai_led"        # the AI reads HR's questions and records answers
    HUMAN_LED = "human_led"  # a human interviewer; the AI is a silent copilot


# The only allowed (type, mode) pairs; also a CHECK constraint on the table.
ALLOWED_SESSION_MODES: dict[SessionType, frozenset[SessionMode]] = {
    SessionType.OA: frozenset({SessionMode.PROCTORED}),
    SessionType.SCREENING: frozenset({SessionMode.AI_LED, SessionMode.HUMAN_LED}),
    SessionType.TECHNICAL: frozenset({SessionMode.HUMAN_LED}),
}


def is_allowed_session_mode(session_type: str, mode: str) -> bool:
    """Whether ``mode`` may run a session of ``session_type``."""
    try:
        return SessionMode(mode) in ALLOWED_SESSION_MODES[SessionType(session_type)]
    except (ValueError, KeyError):
        return False


class ParticipantRole(StrEnum):
    CANDIDATE = "candidate"
    INTERVIEWER = "interviewer"
    OBSERVER = "observer"


class BankItemStatus(StrEnum):
    DRAFT = "draft"
    APPROVED = "approved"
