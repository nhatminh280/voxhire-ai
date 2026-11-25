"""Typed contracts for the multi-agent interview system (treatment).

These Pydantic models are the *machine-readable* interface between the
Orchestrator and every agent (Planning, Assignment, Interview, Inspector,
Proctor), and between the Orchestrator and the Backend. They replace the
reference system's free-text markdown "briefs", which coupled agents through
prose and broke silently.

Design rules:
- Every cross-agent message is a typed contract defined here. Human-facing
  prose lives only in dedicated ``*_narrative`` fields and is never
  load-bearing (no downstream logic parses it).
- Enums are closed sets; validation happens at the service boundary.
- These contracts are ALSO the schema of the evaluation corpus, so the eval
  harness imports the exact models the system runs on — no schema drift.

Pydantic v2.
"""

# The contracts live in one module per group (enums, values, planning, assignment,
# transcript, proctoring, evaluation, orchestration, session_v2, events, effects).
# This module re-exports every public name so ``from app.contracts import X`` is unchanged.

from app.contracts.enums import (  # noqa: F401
    SeniorityLevel,
    Track,
    CodingMode,
    AssignmentType,
    Recommendation,
    Severity,
    RiskLevel,
    SessionValidity,
    SessionPhase,
    InterviewState,
    Variant,
    Difficulty,
    ScoreColumn,
    SkillKind,
    QaPurpose,
    QuestionSource,
    GuardResult,
    HrChoice,
    EndReason,
)
from app.contracts.values import (  # noqa: F401
    Competency,
    JdSkill,
    SkillEvidence,
)
from app.contracts.planning import (  # noqa: F401
    PlanContract,
    ProblemSpec,
    AssignmentDirective,
    HrOverrides,
)
from app.contracts.assignment import (  # noqa: F401
    TestCase,
    QuizQuestion,
    QaQuestion,
    HrLiveQuestion,
    CodingProblem,
    AssignmentContract,
)
from app.contracts.transcript import (  # noqa: F401
    TranscriptTurn,
    TurnPart,
    post_session_text,
    PART_REF_PATTERN,
    REPORT_TEXTS_MAX,
    TranscriptContract,
)
from app.contracts.proctoring import (  # noqa: F401
    ProctorSignal,
    ProctorContext,
    ProctorEpisode,
    ProctorCheckpoint,
    SignalRecord,
    RiskScore,
)
from app.contracts.evaluation import (  # noqa: F401
    CompetencyScore,
    CodingEval,
    CodeRunSummary,
    SkillFinding,
    ScoreCard,
    QuestionScore,
    EvaluationContract,
    EvidenceFlag,
    IntegrityReview,
    FinalReport,
)
from app.contracts.orchestration import (  # noqa: F401
    EvidenceGap,
    OrchestratorDecision,
    InterviewRequest,
)
from app.contracts.session_v2 import (  # noqa: F401
    SessionType,
    SessionMode,
    VALID_KINDS,
    FollowUp,
    SessionQuestion,
    ClosingBlock,
    ScreeningBlock,
    OaQuizItem,
    OaQuiz,
    OaProblem,
    OaCoding,
    OaBlock,
    HumanProblem,
    HumanBlock,
    CandidateInfo,
    JobInfo,
    SessionCreate,
    session_body_hash,
    FollowUpKind,
    QuestionDraft,
    AgentReply,
    QuestionLog,
    QuizResult,
    TestFailure,
    RunResult,
    ProblemResult,
    ClosedPart,
    JudgeGroup,
    JudgeRecord,
    AsrReplacement,
    AsrSegment,
    ASR_MAX_SEGMENTS,
    ASR_MAX_RAW,
    ASR_MAX_REPLACEMENTS,
    ASR_MAX_TERM,
    trim_asr,
    clean_asr,
    AsrLogEntry,
    SlowJob,
    Attempt,
    InspectorInput,
)
from app.contracts.evidence import (  # noqa: F401
    EvidenceJob,
    EvidenceTurn,
    EvidenceFollowUp,
    EvidenceQuestion,
    EvidenceQuizItem,
    EvidenceQuiz,
    EvidenceJudgeGroup,
    EvidenceJudge,
    EvidenceRun,
    EvidenceCoding,
    EvidenceCheckpoint,
    EvidenceIntegrity,
    SessionEvidence,
)
from app.contracts.report_v2 import (  # noqa: F401
    CheckpointDecisionValue,
    ReportCitation,
    ReportCriterion,
    ReportOverall,
    ReportCheckpoint,
    ReportIntegrity,
    ReportMarkdown,
    ReportGrader,
    ReportV2,
)
from app.contracts.events import (  # noqa: F401
    EVENT_ID_PATTERN,
    CheckpointDecision,
    Start,
    PlanReady,
    AssignmentReady,
    LinkReady,
    CandidateJoined,
    CandidateLeft,
    CandidateRejoined,
    CandidateRejoinStarted,
    EndRequested,
    SectionSwitched,
    PrecheckResult,
    QuizAnswered,
    PartSubmitted,
    CandidateSpoke,
    INTERVIEWER_ID_PATTERN,
    InterviewerJoined,
    InterviewerLeft,
    InterviewerSpoke,
    AgentTurn,
    flatten_files,
    CodeSnapshot,
    CodeRun,
    JudgeResult,
    SignalReceived,
    EpisodesDetected,
    HrDecision,
    ReviewSubmitted,
    EvaluationDone,
    EvaluationFailed,
    AgentFailed,
    Tick,
    AgentSpoke,
    CandidateMic,
    HrQuestionAdded,
    WorkerDegraded,
    WorkerLost,
    JobLost,
    ProctorCheckpoints,
    WorkerClosed,
    TranscriptRevised,
    RecordingUrl,
    RecordingComposite,
    RecordingTrack,
    RecordingReady,
    WorkerClosedRecord,
    RecordingReadyRecord,
    Event,
    EVENT_ADAPTER,
    EXTERNAL_EVENTS,
    STORE_EVENTS,
    JOB_EVENTS,
    QA_SIDE_MOVES,
)
from app.contracts.effects import (  # noqa: F401
    CallPlanning,
    CallAssignment,
    CreateLink,
    NotifyHr,
    HrReminder,
    PartIntro,
    TimerWarning,
    Say,
    ReplyRetracted,
    RequestAgentTurn,
    ForwardSignal,
    RunEvaluation,
    ReportChanged,
    Effect,
    InterviewContext,
    LlmCallLog,
)
