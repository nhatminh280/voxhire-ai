# app/orchestrator — máy trạng thái điều khiển mọi buổi

Orchestrator (cổng 8002) **giữ trạng thái và đồng hồ của từng buổi**. BE tạo buổi và báo sự kiện, worker LiveKit là "tai và miệng",
Orchestrator quyết chuyện thời gian rồi báo lại BE bằng webhook. Chạy: `python -m app.orchestrator.serve`.
Hợp đồng: `docs/orchestrator/hop-dong-api-v2.md`. Bản đồ luồng theo phase: `docs/orchestrator/bao-cao/luong-theo-phase.html`.

## Đọc file nào trước
1. `fsm/README.md` rồi `fsm/__init__.py` (`transition`, bảng `_HANDLERS`): luật chuyển trạng thái, thuần, không I/O.
2. `store/sessions.py` (`SessionStore.send`): một sự kiện đi vào, chạy FSM, lưu checkpoint, trả `SessionView`.
3. `api/serve_v2.py` (route v2) và `serve.py` (`build_app`, `main`, sweeper + deliverer chạy nền).

## Một request đi qua đâu
`api/serve_v2.py:send_event` -> `store/sessions.py:SessionStore.send` -> `store/graph.py:Session.send` (LangGraph + checkpoint)
-> `store/runner.py:Runner.process` -> `fsm/__init__.py:transition` -> handler của phase -> effect -> `Runner.execute` (gọi port).
Cuối bước, `graph.py` gọi `background/webhooks.py:build_webhooks`; `SessionStore._sync_outbox` chép vào `background/outbox.py`;
`serve.py:_deliverer` gọi `WebhookSender.deliver_once` để gửi BE. Job chấm v2: `SessionStore._queue_grading` đưa vào
`background/grading.py`; `GraderLoop` chấm ngoài khoá rồi gửi `evaluation_done` / `evaluation_failed` qua `send(caller="job")`.

## Gói con
| Gói | Việc |
|---|---|
| `api/` | route v2, khoá theo bên gọi (`auth.py`), lỗi (`errors.py`) |
| `store/` | `sessions.py` (kho buổi), `graph.py`, `runner.py`, `registry.py` (bảng `open_sessions`), `v2_build.py` (body -> context) |
| `fsm/` | máy trạng thái chia theo phase (xem `fsm/README.md`) |
| `background/` | `sweeper.py` (tick buổi tới hạn, mất worker), `outbox.py`, `webhooks.py`, `webhook_sender.py`, `grading.py` (hàng đợi chấm bền `grading_jobs` + `GraderLoop` chấm song song) |
| `adapters/` | port thật và giả (Inspector, Planning, ...), giữ nguyên chỗ |
| còn lại | `config`, `actions`, `evidence`, `progress`, `ports`, `utterance`, `hr_decision`, ... |

Phụ thuộc hai chiều giữa gói: `store/sessions.py` import `api/auth` và `api/errors`, còn `api/serve_v2.py` import `store/sessions`. Không phải vòng import giữa module; `auth`/`errors` có thể chuyển ra khỏi `api/` sau.
`serve.py` **ở lại gốc gói** vì Docker/compose chạy `python -m app.orchestrator.serve`; đừng chuyển vào `api/`.

## Phase -> file
| Phase | `fsm/` | Phía worker |
|---|---|---|
| 1. OA | `phase1_oa.py` | `agents/interview/v2/worker_v2.py:_run_silent` |
| 2. Screening AI | `phase2_ai.py` | `agents/interview/voice/session.py` |
| 2. Screening người, 3. Phỏng vấn người | `quan_sat.py` | `agents/interview/v2/worker_v2.py:_run_silent`, `v2/speakers_v2.py` |
| Chung mọi phase | `lifecycle.py`, `common.py`, `proctor.py` | `v2/proctor_v2.py` |

## Đường dẫn cũ còn giữ (code ngoài gói đang import)
- `app.orchestrator.sessions`: module mỏng, re-export `store/sessions.py` (dùng bởi `scripts/smoke_lat1_headless.py`).
- `app.orchestrator.fsm`: re-export tên công khai (`transition`, `new_context`, `observe_marks`, ...; dùng bởi `evaluation/qa_flow/run.py`).
- `app.orchestrator.{config,evidence,utterance}` và `adapters.live.{session_ports,inspector}`: không đổi chỗ.
