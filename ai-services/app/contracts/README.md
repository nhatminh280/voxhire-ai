# app/contracts — hợp đồng kiểu (Pydantic) giữa các agent, Orchestrator và BE

Mọi tin đi giữa các thành phần là một model ở đây. Từng là một file `contracts.py` ~1700 dòng; nay chia theo nhóm.
`from app.contracts import X` vẫn chạy cho mọi tên công khai cũ (`__init__.py` re-export tất cả).

## Đọc file nào trước
1. `enums.py`: trạng thái buổi (`InterviewState`), `SessionPhase`, `HrChoice`...
2. `events.py`: sự kiện vào Orchestrator (`Start`, `CandidateSpoke`, `PartSubmitted`, ...) + `EVENT_ADAPTER` (đọc một sự kiện từ JSON).
3. `effects.py`: việc FSM yêu cầu `Runner` làm (`Say`, `RequestAgentTurn`, `RunEvaluation`...) và `InterviewContext` (toàn bộ trạng thái một buổi).
4. `session_v2.py`: body `POST /sessions` v2 (`SessionCreate`, `SessionType`, `SessionMode`, khối OA / screening / human).

## Bảng file -> nội dung
| File | Nội dung |
|---|---|
| `enums.py`, `values.py` | enum, giá trị nhỏ (`Competency`, `JdSkill`) |
| `planning.py` | `PlanContract`, `AssignmentDirective`, `HrOverrides` |
| `assignment.py` | `QuizQuestion`, `QaQuestion`, `CodingProblem`, `AssignmentContract` |
| `transcript.py` | `TranscriptTurn` (+ `parts: [TurnPart]`, các mảnh ứng viên), `TranscriptContract`, `post_session_text` (chữ sau buổi: mảnh chép lại ghép với mảnh sống) |
| `proctoring.py` | `ProctorSignal`, `ProctorCheckpoint`, `RiskScore` |
| `evaluation.py` | `EvaluationContract`, `ScoreCard`, `FinalReport` |
| `evidence.py` | `SessionEvidence` (bằng chứng của một buổi v2 cho người chấm; không tên ứng viên) |
| `orchestration.py` | `InterviewRequest`, `OrchestratorDecision`, `EvidenceGap` |
| `session_v2.py`, `events.py`, `effects.py` | như trên |

## Phase -> file
| Phase | Dùng nhiều nhất |
|---|---|
| 1. OA | `session_v2.py` (`OaBlock`), `events.py` (quiz, judge), `assignment.py` |
| 2. Screening | `session_v2.py` (`ScreeningBlock`), `transcript.py`, `events.py` (`CandidateSpoke`, `AgentTurn`) |
| 3. Phỏng vấn người | `session_v2.py` (`HumanBlock`), `events.py` (`SectionSwitched`, `InterviewerSpoke`) |
| Chung | `proctoring.py`, `evaluation.py`, `effects.py` |

## Đường dẫn cũ còn giữ
`app.contracts` re-export mọi tên công khai (không gồm tên `_private` như `_JudgeData`). Code mới nên import thẳng từ file nhóm. Patch `monkeypatch`
phải đặt ở module **dùng** tên, không đặt ở `app.contracts`. Thêm model mới: viết vào file nhóm rồi thêm vào `__init__.py`.
