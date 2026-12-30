# app/agents/interview — worker LiveKit của buổi phỏng vấn

Worker vào phòng LiveKit, làm "tai và miệng" cho Orchestrator: nghe, chép lời, đẩy mốc giám sát, đọc câu AI nói.
Chạy: `python -m app.agents.interview.agent start`. Bản đồ luồng: `docs/orchestrator/bao-cao/luong-theo-phase.html`.

**Hai file cùng tên `agent`:** `agent.py` (gốc gói) = **cửa vào của worker** (`entrypoint`, `WorkerOptions`);
`voice/agent.py` = **vỏ giọng nói** (`OrchestratorVoiceAgent`, lớp `Agent` của LiveKit). Hai việc khác nhau.

## Đọc file nào trước
1. `agent.py`, hàm `entrypoint` (~10 dòng): có `session_id` + `ORCHESTRATOR_CONTRACT=v2` -> v2; còn lại -> kết thúc job, không nói gì.
2. `v2/worker_v2.py:run_v2_session`: đọc loại buổi từ Orchestrator, chọn voice hoặc im lặng.
3. `orchestrator_path.py`: `OrchestratorClient` (HTTP, ngắn) và `OrchestratorDriver` (gửi sự kiện, chạy `actions`). Riêng `OrchestratorDriver` dài ~1100 dòng (dòng 262–1373), chưa tách.

## Một job đi qua đâu
`agent.py:entrypoint` -> `v2/worker_v2.py:run_v2_session` -> `voice/session.py:_run_orchestrator_session` (`screening`/`ai`) hoặc
`v2/worker_v2.py:_run_silent` (`oa`, `quan_sat`) -> `OrchestratorDriver.send_event` -> Orchestrator trả `actions` -> `OrchestratorDriver.run`.

## Gói con
| Gói | Việc |
|---|---|
| `voice/` | phiên AI nói qua Orchestrator: `agent.py` (vỏ giọng), `session.py` (dựng phiên), `stt.py` |
| `room/` | nối phòng dùng chung: `publish.py` (kiểm tra người gửi gói dữ liệu), `wiring.py` (chép lời, điều khiển kết thúc, t0 giám sát, cấu hình lượt nói) |
| `v2/` | worker v2: `worker_v2.py`, `room_v2.py` (danh tính, `accept_job`), `proctor_v2.py`, `speakers_v2.py` |
| `domain/` | lõi thuần còn lại: `session_config`, `transcript_log`, `question_engine` (Inspector import), `plan_models` |
| file lẻ ở gốc | `orchestrator_path.py` (client + driver gọi Orchestrator), `mic_watch.py` (đổi mute/unmute thành trạng thái micro của ứng viên), `speech_meter.py` (đo VAD/STT, chỉ log độ dài), `stt_probe.py` (log mỗi lần gọi STT), `room_counter.py` (giá trị nhỏ trong metadata phòng, vd `proctor_t0`), `log_redact.py` (che lời ứng viên khỏi log LiveKit) |

## Phase -> file
| Phase | File |
|---|---|
| 1. OA (im lặng, chỉ tick + giám sát) | `v2/worker_v2.py:_run_silent`, `v2/proctor_v2.py` |
| 2. Screening AI (AI nói) | `voice/session.py`, `voice/agent.py`, `room/wiring.py` |
| 2. Screening người, 3. Phỏng vấn người (`quan_sat`) | `v2/worker_v2.py:_run_silent`, `v2/speakers_v2.py` |

`agent.py` giữ `entrypoint`, `build_worker_options` và khối `__main__` (compose + Dockerfile gọi). `app.agents.interview.v2.*` giữ chỗ.
