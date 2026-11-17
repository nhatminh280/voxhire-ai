# app/agents/interview — worker LiveKit của buổi phỏng vấn

Worker vào phòng LiveKit, làm "tai và miệng" cho Orchestrator: nghe, chép lời, đẩy mốc giám sát, đọc câu AI nói.
Chạy: `python -m app.agents.interview.agent start`. Bản đồ luồng: `docs/orchestrator/bao-cao/luong-theo-phase.html`.

**Hai file cùng tên `agent`:** `agent.py` (gốc gói) = **cửa vào của worker** (`entrypoint`, `WorkerOptions`);
`voice/agent.py` = **vỏ giọng nói** (`OrchestratorVoiceAgent`, lớp `Agent` của LiveKit). Hai việc khác nhau.

## Đọc file nào trước
1. `agent.py:entrypoint` (151 dòng): có `session_id` -> v2; có `interview_id` + tiếng Việt -> voice qua Orchestrator; còn lại -> legacy.
2. `v2/worker_v2.py:run_v2_session`: đọc loại buổi từ Orchestrator, chọn voice hoặc im lặng.
3. `orchestrator_path.py`: `OrchestratorClient` (HTTP) và `OrchestratorDriver` (gửi sự kiện, chạy `actions`). Một lớp ~1100 dòng, chưa tách.

## Một job đi qua đâu
`agent.py:entrypoint` -> `v2/worker_v2.py:run_v2_session` -> `voice/session.py:_run_orchestrator_session` (`screening`/`ai`) hoặc
`v2/worker_v2.py:_run_silent` (`oa`, `quan_sat`) -> `OrchestratorDriver.send_event` -> Orchestrator trả `actions` -> `OrchestratorDriver.run`.

## Gói con
| Gói | Việc |
|---|---|
| `voice/` | phiên AI nói qua Orchestrator: `agent.py` (vỏ giọng), `session.py` (dựng phiên), `stt.py` |
| `room/` | nối phòng dùng chung: `publish.py` (tin tới HR), `wiring.py` (chép lời, điều khiển kết thúc, giám sát) |
| `v2/` | worker v2: `worker_v2.py`, `room_v2.py` (danh tính, `accept_job`), `proctor_v2.py`, `speakers_v2.py` |
| `legacy/` | đường cũ không qua Orchestrator (`engine.py`, `legacy/session.py:run_legacy_session`) |
| `domain/` | lõi thuần của đường cũ (plan, prompt, `question_engine`, `pacing`) |

## Phase -> file
| Phase | File |
|---|---|
| 1. OA (im lặng, chỉ tick + giám sát) | `v2/worker_v2.py:_run_silent`, `v2/proctor_v2.py` |
| 2. Screening AI (AI nói) | `voice/session.py`, `voice/agent.py`, `room/wiring.py` |
| 2. Screening người, 3. Phỏng vấn người (`quan_sat`) | `v2/worker_v2.py:_run_silent`, `v2/speakers_v2.py` |

## Y6 — xoá đường cũ (SOW)
- [ ] Xoá `legacy/`, `workflow.py` (chỉ legacy dùng) và nhánh legacy trong `agent.py:entrypoint`; `domain/pacing.py`, `lifecycle.py`: grep lại trước khi xoá. Giữ `domain/question_engine.py` (Inspector còn import).
- [ ] Xoá phần chỉ legacy còn trong `room/`: `_sender_trusted`, `_publish_mic_control` (`publish.py`), `_TurnTags` (`wiring.py`),
  nhánh `driver` / `hr_voice` của `_wire_transcript`, chú thích chuỗi ở `wiring.py:~89,91` (`"QuestionEngineDriver"`, `"HRVoiceSidecar"`).

## Đường dẫn cũ còn giữ
`voice/` không import `legacy/`, nên xoá `legacy/` không gãy voice. `agent.py` giữ `entrypoint`, `uses_orchestrator`, khối `__main__` (compose + Dockerfile gọi). `app.agents.interview.v2.*` giữ chỗ.
