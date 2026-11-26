"""Entity layer — every table of the three-phase pipeline (SOW-01…07).

Layers:  routes/ (HTTP)  →  services.py · evaluator.py · mail.py (logic)  →  entities/ (tables)  →  db.py

                                 ┌──────────┐
                                 │  users   │ the ONE HR account
                                 └──────────┘
 ┌────────────┐ 1   N ┌──────────┐ 1   3 ┌──────────────┐ 1  N ┌──────────────────────┐
 │ candidates ├───────┤  cases   ├───────┤   sessions   ├──────┤ participants         │
 └────────────┘       └────┬─────┘       │ (3 phases)   │      │ reschedule_requests  │
                           │ 1           └──────┬───────┘      │ integrity_events     │
                           │ N                  │ 1            │ recording_parts      │
                    ┌──────┴─────────┐          │ N            │ answers              │
                    │ case_decisions │          └──────────────┤ transcript_lines     │
                    └────────────────┘                         │ segments (stations)  │
 ┌──────────┐ ┌───────────────┐ ┌──────────────┐               │ session_notes        │
 │ problems │ │ question_sets │ │ activity_log │               │ session_scorecards   │
 └──────────┘ └───────────────┘ └──────────────┘               └──────────────────────┘
   (bank, versioned id@version)    (audit)
"""
from .audit import Activity, log
from .bank import Problem, QuestionSet
from .base import TS, now, uid
from .candidate import Candidate, Case, CaseDecision
from .evidence import Answer, Note, Scorecard, Segment, TranscriptLine
from .integrity import IntegrityEvent, RecordingPart
from .session import Participant, PhaseSession, RescheduleRequest
from .user import User

__all__ = ["Activity", "Answer", "Candidate", "Case", "CaseDecision", "IntegrityEvent", "Note", "Participant",
           "PhaseSession", "Problem", "QuestionSet", "RecordingPart", "RescheduleRequest", "Scorecard", "Segment",
           "TS", "TranscriptLine", "User", "log", "now", "uid"]
