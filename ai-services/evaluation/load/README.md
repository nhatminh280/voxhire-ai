# Đo tải Orchestrator v2

`orchestrator_load.py` dựng app thật (`build_app(store, contract="v2", ...)` với sweeper, vòng gửi webhook và vòng chấm đều bật) trên một `SessionStore`
thật, rồi gọi nó qua HTTP trong cùng tiến trình (`httpx.AsyncClient` + `ASGITransport`): định tuyến, xác thực và serialise đều nằm trong số đo.
Chỉ các cổng (Interview, Inspector) là giả; chúng **ngủ thật** trong thread của pool (cái cần đo là chặn), không dùng đồng hồ giả.

**Không phải test, không chạy trong CI**: tên file không có `test_`, trong file không có test, pytest không thu thập (`python_files = test_*.py`).
Không gọi LLM thật, không cần khoá. Số đo cho đợt 3: `docs/orchestrator/do-tai-dot-3.md`.

## Cách chạy

Từ `ai-services/`:

```bash
# (a) 20 buổi screening AI đang nói, lượt AI 6 s, 150 s
.venv/bin/python -m evaluation.load.orchestrator_load --steady 20 --duration 150 --agent-delay 6 \
    --out evaluation/load/runs/a-memory.json

# (b) 100 buổi kết thúc cùng lúc, chấm 25-50 s, GRADER_CONCURRENCY = 10
.venv/bin/python -m evaluation.load.orchestrator_load --burst 100 --grade-delay 25..50 --grader-concurrency 10 \
    --out evaluation/load/runs/b-c10-memory.json

# (c) cả hai cùng lúc
.venv/bin/python -m evaluation.load.orchestrator_load --steady 20 --burst 100 --agent-delay 6 \
    --grade-delay 25..50 --grader-concurrency 10 --out evaluation/load/runs/c-c10-memory.json

# Postgres (chỉ container ném đi 127.0.0.1:55432/orchtest; DSN lấy từ biến môi trường, không bao giờ in ra)
ORCHESTRATOR_TEST_DSN=... .venv/bin/python -m evaluation.load.orchestrator_load --backend postgres --burst 100 ...
```

Cờ: `--steady N` (buổi ứng viên nói liên tục), `--burst N` (buổi chờ rồi cùng kết thúc), `--sessions N` (viết tắt cho `--steady N`), `--agent-delay S`,
`--grade-delay A..B`, `--grader-concurrency C`, `--llm-workers` (`ORCH_LLM_WORKERS`), `--reply-wait` (`ORCH_REPLY_WAIT_S`), `--backend memory|postgres`,
`--pg-pool-size` (cỡ pool Postgres, mặc định như server), `--qa-silence-s` (mặc định 3600: AI không nhắc buổi im lặng trong lúc đo),
`--duration`, `--tail`, `--get-period`, `--ramp`, `--settle`, `--timeout`, `--seed`, `--out`. `--help` có mô tả đầy đủ. Trong lúc chạy, harness in một dòng đếm mỗi 30 s (stderr).

## Nó làm gì

- **Worker giả** mỗi buổi: `tick` mỗi 5 s; buổi *steady* thêm `candidate_spoke` mỗi 20 s (chờ lời đáp, rồi `agent_spoke`); khi buổi hết (`evaluating`) gửi `worker_closed` một lần.
- **BE giả** mỗi buổi: `GET /sessions/{id}` mỗi `--get-period` (5 s).
- **Điểm chặn** (`--burst`): chờ mọi buổi burst nhận câu hỏi đầu, nghỉ `--settle`, rồi mỗi buổi nhận một `candidate_spoke` và lượt đóng kết thúc ngay (không ngủ).
- **Sink webhook giả** nhận webhook qua `WebhookSender` thật và ghi giờ `report.ready` đầu tiên của từng buổi burst.
- Kết quả: p50 / p95 / max của `GET` và `events` (tick, candidate_spoke, agent_spoke) theo nhóm (steady / burst, đang chạy / đã kết thúc) và cùng số đó **trong cửa sổ chấm**
  (từ điểm chặn tới `report.ready` cuối); số lần worker quá 75 s (timeout thật của worker); độ trễ event loop; thời gian từ lúc buổi kết thúc tới `report.ready` (p50 / p95 / max);
  số job chờ / chạy lớn nhất trong hàng đợi chấm; thời gian từng lần đọc/ghi checkpoint (kể cả chờ khoá), số lõi CPU bận (cả lần chạy và từng giây quanh điểm chặn), thống kê pool Postgres;
  số log WARNING+ (chỉ mẫu câu, không tham số). Dùng `--grade-delay 1..2` để chỉ còn lại lúc 100 buổi kết thúc cùng lúc (không đợi chấm).
- Chỉ ghi số đếm, id, thời gian. Chữ trong buổi là chữ giả cố định.

## Lưu ý khi đọc số

- Máy dev (20 nhân, 15 GB), không phải homeserver i3; LLM giả; HTTP trong tiến trình (không có mạng, không có uvicorn, không có TLS). Client và server chung một event loop: số đo
  phía client gồm cả thời gian loop bận việc của harness (cận trên của độ trễ thật, không phải cận dưới).
- `steady.spoke` gồm cả thời gian chờ lượt AI (đúng bằng `--agent-delay` khi có thread rảnh); chờ thêm nghĩa là nhóm `ORCH_LLM_WORKERS` đã đầy.
- Chạy Postgres: harness xoá buổi của chính nó ở cuối (huỷ, rồi `DELETE`), nhưng bảng khác trong schema `orchestrator` của container giữ lại hàng của lần chạy khác.
