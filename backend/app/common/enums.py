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
