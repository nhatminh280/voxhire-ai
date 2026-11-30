"""Input and output models of the proctor risk brain (`app.proctor.risk.assess`).

All times are epoch seconds (floats). The input carries no candidate name, no file path and no media: only the integrity
events the backend already stored, plus the time frames the rules need. Extra keys the backend may send are ignored.
"""
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

Level = Literal["low", "medium", "high", "insufficient"]

# The only `details` keys that cross the bridge (no device labels, no text; they can carry personal data). The backend
# whitelists the same keys; this is the belt and braces.
DETAIL_KEYS = frozenset({"detector", "key", "reason", "stale", "duplicate_of", "server_check", "server_static", "internal",
                         "inventory", "source"})


class RiskEvent(BaseModel):
    """One integrity event as stored by the backend (`integrity_events`)."""

    id: str
    kind: str
    source: str = "browser"  # browser | server | orchestrator
    severity: str = ""
    counted: bool = True
    review_status: str = "unreviewed"  # unreviewed | confirmed | dismissed
    started_at: float
    ended_at: float | None = None
    details: dict = Field(default_factory=dict)

    @field_validator("details")
    @classmethod
    def _keep_known_keys(cls, v: dict) -> dict:
        return {k: x for k, x in v.items() if k in DETAIL_KEYS}


class AnswerWindow(BaseModel):
    """Phase 2: from the AI question to the end of the candidate's answer (`start`/`end` of the spoken answer)."""

    question_id: str
    asked_at: float
    start: float | None = None
    end: float | None = None


class RecordingPart(BaseModel):
    started_at: float
    # None (the backend should send `ended_at or last_chunk_at`, as `_part_view` does): nothing proves this part has any
    # video, so it counts as empty; a gap is then reported rather than hidden (R6 is medium-only, never a live alert)
    ended_at: float | None = None


class Station(BaseModel):
    """Phase 3 time frame (a coding station, a Q&A block ...)."""

    t0: float
    t1: float | None = None  # None: still running (a live call); read as the request's `ended_at`
    kind: str = ""


class FocusMark(BaseModel):
    """OA: the candidate switched to task `task_id` at `at`."""

    task_id: str
    at: float


class TaskResult(BaseModel):
    """OA: whether the candidate's last run of task `task_id` passed every test."""

    task_id: str
    all_passed: bool = False


class RiskRequest(BaseModel):
    phase: Literal["oa", "screening", "interview"]
    language: Literal["vi", "en"] = "vi"
    started_at: float
    ended_at: float
    ai_assist: bool = True
    server_checking: bool = False  # the server is still checking the video: the result is provisional
    server_checked: bool = False  # the server finished and covered the video. Never inferred: the backend must say so
    # A call made DURING the phase (live HR alert): `ended_at` is "now", an open event may still be going on, and `alert`
    # is filled. After the phase (False, the report) an open event lost its end and counts as zero seconds.
    live: bool = False
    not_checked: list[str] = Field(default_factory=list)
    events: list[RiskEvent] = Field(default_factory=list)
    recording_parts: list[RecordingPart] = Field(default_factory=list)
    stations: list[Station] = Field(default_factory=list)
    focus: list[FocusMark] = Field(default_factory=list)
    answer_windows: list[AnswerWindow] = Field(default_factory=list)
    task_results: list[TaskResult] = Field(default_factory=list)  # OA only

    @model_validator(mode="after")
    def _close_open_frames(self) -> "RiskRequest":
        """An open station (a call made during the phase) runs to `ended_at` ("now"); a recording part with no end counts
        as empty (see `RecordingPart.ended_at`)."""
        self.recording_parts = [p if p.ended_at is not None else p.model_copy(update={"ended_at": p.started_at})
                                for p in self.recording_parts]
        self.stations = [s if s.t1 is not None else s.model_copy(update={"t1": self.ended_at}) for s in self.stations]
        return self


class Finding(BaseModel):
    rule: str  # R1 .. R7
    level: Literal["medium", "high"]
    text: str
    event_ids: list[str] = Field(default_factory=list)
    t: float  # epoch seconds of the first event (the backend turns it into the play-from point)


class Coverage(BaseModel):
    checked: list[str] = Field(default_factory=list)
    not_checked: list[str] = Field(default_factory=list)


class RiskResult(BaseModel):
    level: Level
    provisional: bool = False
    reasons: list[str] = Field(default_factory=list)
    findings: list[Finding] = Field(default_factory=list)
    coverage: Coverage = Field(default_factory=Coverage)
    note: str = ""
    # The live HR alert (phases 1 and 3, `live` requests only): every "high" finding in order, each with "maybe a poster"
    # (faces only the browser saw, none confirmed) and what is still going on; "" unless the level is "high", "" in phase 2
    # (screening) and "" after the phase (`live` false).
    alert: str = ""
