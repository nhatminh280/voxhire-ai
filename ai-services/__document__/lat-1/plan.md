# Lát 1 VoxHire: hỏi đáp bằng giọng đi qua Orchestrator — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Buổi phỏng vấn tiếng Việt trên VoxHire do Orchestrator của đồ án điều khiển (FSM + Interview core v7 + rào), build **đúng luật của Orchestrator**; mọi chỗ VoxHire chưa khớp được bù bằng **một adapter tạm duy nhất**, mỗi chỗ bù gắn với một requirement cho team BE/FE.

**Architecture:** Ba tầng tách bạch.
1. **Lõi Orchestrator** (FSM, runner, graph, Interview core, rào, lớp LLM): giữ nguyên luật đồ án. Lát 1 chỉ thêm **một luật** người dùng đã chốt: vào lại thì hỏi lại câu đang dở (I32, Task 1).
2. **Tay chân của Orchestrator** (của mình, không phụ thuộc VoxHire): process HTTP `python -m app.orchestrator.serve` (cổng 8002, checkpoint Postgres schema `orchestrator`) nói theo **hợp đồng API**; worker LiveKit chỉ là tai và miệng: gửi sự kiện, làm theo hành động `say` / `switch_mode` / `end`.
3. **Keo VoxHire tạm** (`app/orchestrator/adapters/voxhire.py`, bật bằng `ORCHESTRATOR_VOXHIRE_GLUE=1`): đổi dữ liệu VoxHire hiện có sang hợp đồng, tự cho qua precheck/quiz, tắt lời phần làm bài khi không có đề. Team làm xong requirement nào thì xoá phần keo tương ứng; lõi và tay chân không đổi.

**Tech Stack:** Python 3.12, FastAPI + uvicorn, LangGraph 1.2.14 + `langgraph-checkpoint-postgres` 3.2.0 (psycopg 3.3.6, psycopg-pool 3.3.3), livekit-agents 1.6.9, httpx, pytest (asyncio_mode=auto).

**Spec:** `ai-services/__document__/lat-1/spec.md`. Code: `~/Desktop/VoxHire`, nhánh `feat/ai-orchestrator`. Đường dẫn dưới đây tính từ `~/Desktop/VoxHire/ai-services/` trừ khi ghi khác.

**Lịch sử plan:** bản 1 (8b863c5) → chạy thử giả định + review đối kháng Opus (1 BLOCKER, 12 MAJOR, 20 MINOR; mã `[Rv#]`) → bản 2 (3f2f5b4) → người dùng 2026-10-27: "build theo luật Orchestrator, đưa requirement cho team refactor, không phá luật"; chọn "lõi đúng luật + 1 adapter tạm" và "sửa lỗ hổng vào lại trong FSM" → bản 3 (9363d76) → review bản 3 (Opus: 0 BLOCKER, 4 MAJOR, 17 MINOR; mã `[R3#]`) → **bản 3.1 (này)**.

## Global Constraints

- Chỉ làm trên nhánh `feat/ai-orchestrator`; không đụng `main`; không push (người dùng duyệt từng lần push).
- Không sửa `backend/`, `frontend/` của VoxHire. Không sửa `app/orchestrator/runner.py`, `graph.py`, `app/agents/interview_core/`, `app/llm/`. `app/orchestrator/fsm.py` **chỉ** sửa ở Task 1 (luật I32).
- **Luật keo:** mọi code biết hình dạng dữ liệu VoxHire hiện tại hoặc bù chỗ VoxHire thiếu chỉ được nằm trong `app/orchestrator/adapters/voxhire.py`, trừ **một** dòng phía worker (Task 8 bước 2) gửi `voxhire_detail`. Mỗi khối keo có chú thích `# KEO TẠM — xoá khi: <mã requirement>`. Ngoài `serve.py`, không file nào import `adapters.voxhire`.
- `docker-compose.yml`, `docker-compose.cpu.yml`: chỉ thêm service `orchestrator` và biến `ORCHESTRATOR_URL` cho `interview-agent` (không thêm `depends_on`) [Rv25].
- Đường tiếng Anh (luồng cũ) giữ nguyên hành vi. Tham số mới thêm vào hàm dùng chung của luồng cũ đều có mặc định giữ hành vi cũ.
- **Test boundary:** `test_orchestrator_never_imports_interview_core` đánh rớt mọi file dưới `app/orchestrator/` ngoài `adapters/live/` có **chuỗi** `interview_core` (kể cả chú thích). Code dùng `LiveInterview` nằm trong `app/orchestrator/adapters/live/` [Rv29].
- Lệnh test:
  - Orchestrator: `.venv/bin/python -m pytest test/orchestrator -q` — baseline **425 passed, 3 deselected**, phải giữ xanh.
  - Toàn bộ: `.venv/bin/python -m pytest -q --continue-on-collection-errors` — baseline **521 passed, 16 failed, 3 errors, 3 deselected**. Trước Task 1 lưu danh sách đỏ vào ledger (`... 2>&1 | grep -E "^(FAILED|ERROR)" > baseline-red.txt`); sau mỗi task danh sách đỏ không thêm dòng [Rv12].
  - Kịch bản: `.venv/bin/python -m app.orchestrator.run --all --quiet` → 19 dòng `ĐẠT`.
- Code AI theo quy ước đồ án: chú thích ngắn như file xung quanh, `(Claude chọn)` cạnh lựa chọn của Claude.
- Key chỉ ở `.env` gốc repo; không in, không log, không commit key; không log DSN Postgres.
- Commit: `git -c user.name="<author-name>" -c user.email=<author-email> commit -m "..."`, cuối message có `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
- Prompt Interview **v7**, biến thể **V3**.
- Dừng và báo người dùng sau mỗi phần (A, B, C, D).

## Hợp đồng API của Orchestrator (đích cho team; lõi + tay chân chỉ biết hợp đồng này)

- `POST /sessions` — body **một trong hai**:
  - Hợp đồng: `{"interview_id": str, "request": {"candidate_name", "position", "jd", "cv", "level", "overrides"?}}` (trường của `InterviewRequest`; `scheduled_at` do server đặt).
  - Keo (chỉ khi `ORCHESTRATOR_VOXHIRE_GLUE=1`): `{"interview_id": str, "voxhire_detail": dict, "default_level": str = "junior"}`.
  - Trả `SessionView`.
- `POST /sessions/{id}/events` — `{"type": <sự kiện ngoài>, ...trường}`; `ts` trong body bị ghi đè. Trả `SessionView`.
- `GET /sessions/{id}`, `GET /health`.
- `SessionView = {"interview_id", "state", "created", "actions": [{"say": str} | {"switch_mode": "code"} | {"end": true}], "rejected": [str]}`.
- Tài liệu cho team: `docs/orchestrator/hop-dong-api.md` (Task 6).

## Bảng keo tạm ↔ requirement (Task 6 ghi vào tài liệu team)

| Keo trong `adapters/voxhire.py` | Vì VoxHire hiện thiếu | Xoá khi team làm |
|---|---|---|
| K1 `request_from_detail`: JD = chức danh + `plan.interview_brief` + `plan.assignment_brief`; CV = `cv_fields` | `GET /interviews/{id}` không trả JD/CV gốc, không có `level` [Rv1] | B1 + B8 (BE gọi `POST /sessions` theo hợp đồng, gửi `jd`, `cv`, `level`) |
| K2 `problems_from_detail` + `VoxHireAssignment` + `HrOverrides.problems` theo đề VoxHire, số phút mặc định của cấp | VoxHire có 1 đề, độ khó tuỳ ý | B3 (assignment = danh sách bài theo directive) |
| K3 tự gửi `precheck_result(passed, consent)` + `part_submitted` ngay sau `candidate_joined` | Chưa có màn kiểm tra thiết bị, chưa có màn quiz | F2 + F3 |
| K4 tắt mọi `say` của phần làm bài khi buổi do keo tạo **và** không có đề code VoxHire (bài cognitive) — đánh dấu dương `source="voxhire-no-problem"` chỉ keo đặt, buổi tạo theo hợp đồng không bị ảnh hưởng [R3#4] | Cognitive là loại bài thay cho code [Rv24] | D3 + F3 (cognitive thành quiz) |

## Rulings (ghi vào ledger khi chạy)

- **R1** Không đổi mặc định `InterviewRules.prompt_version` (`"v5"`, nhiều test dựa vào); cổng live của server dùng `InterviewRules(prompt_version="v7")` — đây là cách thực hiện I30 "v7 ở lát 1" (spec §2.1 và dòng I30 được sửa câu chữ cho khớp) [R3#20].
- **R2** Mỗi buổi một `LiveInterview` + `LlmClient` + `Budget`; một `CallLogger` dùng chung cả process [Rv27].
- **R3** Đồng hồ = `time.time()` epoch; `scheduled_at` = lúc `POST /sessions`; `ts` trong body bị ghi đè [Rv17, Rv33].
- **R5** (keo K1) Cấp: `detail["level"]` nếu ∈ {intern, junior, mid, senior}, không thì `default_level` [Rv18].
- **R6** Lượt nói lỗi: đếm liên tiếp; **quá** `orchestrator_max_failures` (3) — lỗi thứ 4 — thì kết thúc, lần 1–3 nói `APOLOGY` [Rv30]. `tick` lỗi không xin lỗi, không đếm; lỗi liên tục ≥ `orchestrator_unreachable_s` (60 s) thì kết thúc.
- **R7** Không gửi `tick` khi ứng viên đang nói hoặc trong 3 s sau khi ngừng; mọi `say` của đường Orchestrator `allow_interruptions=True` để lượt nói không bị LiveKit bỏ [Rv3].
- **R8** Ứng viên không quay lại: không ai gửi `tick`, buổi nằm ở `disconnected`; tự quét là việc lát 2.
- **R12** Orchestrator không gọi được lúc bắt đầu (2 lần, cách 1 s) → buổi đó chạy luồng cũ + log cảnh báo (an toàn vận hành, không phải keo; tắt bằng `orchestrator_fallback_legacy: false`) [Rv10].
- **R13** Ứng viên ngắt kết nối có hai kiểu [R3#3]:
  - `AgentSession` đóng (ứng viên tải lại trang / rời chủ động): **rời phòng trước** (`ctx.shutdown()` hoặc ngắt room) rồi `await` gửi `candidate_left` (timeout 10 s) — để `join-token` thấy phòng trống và dispatch agent mới ngay; khoá FIFO theo buổi ở server giữ `candidate_left` cũ đi trước sự kiện của worker mới [Rv5, Rv6, R3#18].
  - `participant_disconnected` mà `AgentSession` vẫn mở (rớt mạng, SDK sẽ tự nối lại bằng token cũ, không qua `join-token`): gửi `candidate_left`, ngừng `tick`, **giữ job** tới hết `rejoin_window_s`; `participant_connected` (không phải `agent-*`) → gửi `candidate_rejoined`, chạy hành động, tick lại; hết cửa sổ mà chưa vào lại → rời phòng.
  - Buổi kết thúc (`end`, `control:end`) → rời phòng.
- **R14** `control:end` hoặc proctoring kết thúc buổi → `driver.mark_ended()`: ngừng chuyển lời, ngừng `tick`, không gửi `candidate_left` [Rv4].
- **R15** Timeout HTTP worker 75 s (≥ 3 × 15 s + chờ khoá); quá nữa thì FSM có thể đã ghi câu hỏi ứng viên không nghe — ghi vào giới hạn [Rv7].
- **R16** Server bỏ qua `tick` khi chưa tới mốc kế tiếp (không ghi checkpoint mỗi giây), có test tương đương [Rv11].
- **R17** `NotifyHr`, `WarnCandidate`, … ghi log (`LoggingNotifier`); báo cáo Inspector giả ghi `logs/orchestrator-reports/{id}.json` [Rv13].
- **R18** FSM tới `failed` → `say FAILED_LINE` trước `end` [Rv19].
- **R19** Proctoring của VoxHire giữ nguyên (X1 chưa chốt); có thể `interrupt` câu agent; driver chờ khi `reminding` bật [Rv20].
- **R20** Worker chết giữa buổi (job mới thấy state đang trong buổi, không có `candidate_left`): worker gửi `candidate_left` rồi `candidate_rejoined` để chính luật I32 của FSM hỏi lại — worker không tự vá. Chạy hành động của **cả hai** phản hồi theo thứ tự [R3#2]. Thời gian worker chết không tính là "vắng": đồng hồ các phần vẫn chạy (giới hạn lát 1).
- **R21** Bất biến của driver: sau **bất kỳ** phản hồi nào có `state ∈ END_STATES` mà driver chưa `ended` → `run([{"end": True}])` [R3#2].
- **R22** VoxHire là nơi giữ code chính của Orchestrator từ 2026-10-27 (bước 0 đã chép sang); `adaptive-interview-agents/orchestrator/` thành bản lưu trữ, không port I32 về đó; dòng I32 ghi rõ điều này [R3#9].

## Đã kiểm chứng bằng chạy thử (mock ports, đồng hồ epoch; review xác nhận)

- `Session.create` với `HrOverrides.problems=[medium 15]` → `scheduled`, 1 bài medium. FSM chỉ kiểm số bài + độ khó.
- `candidate_joined` → `precheck` (+ `notify_hr` late_join vô hại). `precheck_result(passed, consent)` → `in_quiz` + `part_intro:quiz`. `part_submitted` → `in_qa` + `part_intro:qa` + phần tử trace `agent_turn` có `text`.
- Phần tử trace: `{"event", "from", "to", "rejected", "effects"}`; mỗi `AgentTurn` là một phần tử riêng (`from == to`).
- Deadline hỏi đáp = lúc vào `in_qa` + `qa_minutes*60` (junior 720 s); tick đúng deadline chưa chuyển (`qa_answer_grace_s=120`); +121 → `in_coding` + `part_intro:coding` + `agent_turn`.
- Hết giờ bài → `say` TIME_UP + `agent_turn` câu hỏi lại; hết `post_problem_cap_s` → `evaluating` (`say` THANKS + `run_evaluation`) → `completed` trong **cùng** trace.
- `candidate_left` ở `in_qa` → `disconnected`; `candidate_rejoined` trong 5' → về state cũ, deadline cũ, **`silence_due=None`, không có lượt agent** (lỗ hổng sửa ở Task 1). FSM xử lý hạn đã qua khi nhận **bất kỳ** sự kiện nào: `candidate_rejoined` ở +400 s → `awaiting_hr` + `rejected`.
- Vào lại khi bài đã hết giờ trong lúc vắng → phần tử `disconnected → in_coding` có `say` TIME_UP + `agent_turn`.
- MockInterview trả `AgentReply()` cho `qa_silence`/`coding_speech`/`coding_silence`.
- `Session.send` trả `recovered + last_trace`; `Session.attach` thiếu buổi → `ValueError("no session …")`; `create` trùng → `ValueError`; sự kiện nội bộ → `ValueError`; `EVENT_ADAPTER` sai → `ValidationError` (là `ValueError`).
- Backend: `switch-mode` nhận `mode` qua query param; `/end` phát `control:end`, không xoá phòng; `join-token` dispatch agent mới chỉ khi phòng không có `agent-*`; dispatch metadata `{"interview_id", "config": {"language": lower}}`; `InterviewDetail` **không có** `jd_text`, `cv_text`, `language`, `level`.
- livekit 1.6.9 không LLM: `on_user_turn_completed` vẫn được gọi, lượt user không vào chat context; `say()` chỉ cần TTS; `Agent(instructions="")`, `ChatContext()`, `ChatMessage(role="user", content=[...]).text_content` dựng được trong test; có `user_state`, sự kiện `user_state_changed`; câu **không cho ngắt** đang phát thì lượt ứng viên bị bỏ trước hook (`agent_activity.py:2437`); `JobContext.shutdown()` là hàm thường; return khỏi entrypoint không làm agent rời phòng.
- Postgres: `PostgresSaver(ConnectionPool)` + `.setup()` (autocommit, `prepare_threshold=0`, `row_factory=dict_row`, `options="-c search_path=orchestrator"`); ba gói resolve sạch.
- Image: `WORKDIR /app`, `VOXHIRE_REPO_ROOT=/app`, `configs/` + `prompt_files` có trong image; `log_path` → `/app/logs`; key OpenRouter chỉ đọc lúc gọi LLM.

## Review Focus

1. Lượt nói của ứng viên không bao giờ mất (LiveKit bỏ khi agent đang nói, `tick` nhắc đè, chạy song song). Test: Task 4 `test_events_of_one_session_run_one_at_a_time`; Task 7 `test_no_tick_while_candidate_speaking`, `test_says_allow_interruptions`.
2. Vào lại: FSM hỏi lại đúng một lần, đồng hồ im lặng chạy lại, màn hình về đúng phần; quá 5' thì kết thúc. Test: Task 1 `test_rejoin_*`; Task 4 `test_rejoin_*`; Task 7 `test_rejoin_*`.
3. Kết thúc từ bất kỳ phía nào → nói xong câu cuối, `/end` đúng một lần (trừ khi VoxHire tự kết thúc), không gửi `candidate_left`, rời phòng. Test: Task 7 `test_say_is_played_out_before_end`, `test_external_end_stops_forwarding`; Task 8 `test_close_leaves_room_then_sends_left`, `test_network_drop_keeps_job_and_rejoins`.
4. Orchestrator chết / chậm / restart. Test: Task 8 `test_bootstrap_failure_falls_back_to_legacy`; Task 7 `test_turn_failures`; Task 4 `test_restart_attaches_from_checkpoint`.
5. Lõi không biết gì về VoxHire. Test: Task 6 `test_glue_is_isolated`; Task 5 `test_glue_body_rejected_when_glue_off`.

---

# Phần A — Lõi Orchestrator

### Task 1: Luật I32 — vào lại thì hỏi lại câu đang dở (sửa FSM)

**Files:**
- Modify: `app/orchestrator/fsm.py` (`_rejoined` và hằng số mới)
- Test: file test FSM đang chứa các test rời/vào lại (`grep -ln "CandidateRejoined" test/orchestrator`), thêm test vào đó
- Docs (repo đồ án `~/Desktop/adaptive-interview-agents`): `docs/interview-quyet-dinh.md` thêm dòng I32

**Interfaces:**
- Produces: `REJOIN = "Chào mừng bạn quay lại, mình tiếp tục nhé."` (cạnh `THANKS`, `TIME_UP`; câu chữ *Claude chọn*).

Luật (người dùng chốt 2026-10-27, I32): trong `_rejoined`, sau khi tính xong `effects` như hiện nay, nếu `c.state ∈ {in_qa, in_coding}`:
1. Chèn `Say(text=REJOIN)` ngay sau `NotifyHr(kind="rejoined")`.
2. Nếu phần còn lại của `effects` **không có** `Say` và **không có** `RequestAgentTurn` (không có gì mới để nói):
   - Tìm **câu đang dở** = lượt `role == "agent"` cuối cùng trong `c.transcript.turns` thoả: `turn.phase == phase_of(c)`; ở `in_coding` thêm `turn.ts >= c.problem_started_at`; và **không** phải câu nhắc/câu trả lời phụ — tức lượt có mục `c.question_log` cùng `turn_index` với `trigger ∈ {"qa_silence", "coding_silence", "coding_speech"}` thì bỏ qua (lượt không có mục question_log thì giữ) [R3#1, R3#7].
   - Có câu đang dở → thêm `Say(text=<content>)` và đặt lại đồng hồ im lặng: `in_qa` và `not c.qa_time_up` → `c.silence_due = e.ts + r.qa_silence_s`; `in_coding` và `not c.post_problem_open` → `c.silence_due = e.ts + r.coding_silence_s`; trường hợp khác giữ nguyên `silence_due` [R3#8].
   - Không có câu đang dở (phần mới được mở ngay lúc ứng viên rời, lượt mở đầu bị runner bỏ vì stale) → thêm `RequestAgentTurn(trigger="qa_start")` (in_qa) hoặc `RequestAgentTurn(trigger="problem_start")` (in_coding). Lượt trả lời tự đặt `silence_due` [R3#1].
3. Không đổi gì khác (deadline, warned, state).
Ở `precheck` và `in_quiz` không thêm gì.

- [ ] **Step 1: Viết test** trong file mới `test/orchestrator/test_rejoin_i32.py`, dựng như `test_session.py` [R3#6]: `Session.create(id, make_request(SeniorityLevel.junior), Variant.V3, mock_ports(), TimingRules(), MemorySaver())` (`make_request`, `T0` từ `test/orchestrator/factories.py`); đi tới `in_qa` bằng `CandidateJoined(T0)`, `PrecheckResult(T0+1, passed=True, consent=True)`, `PartSubmitted(T0+2)`; `Q0` = `text` của phần tử `agent_turn` đầu tiên trong trace của `PartSubmitted`; `says(trace)` = các `text` của hiệu ứng `say` theo thứ tự.

```python
def test_rejoin_in_qa_repeats_last_question_and_restarts_silence():
    # left T0+10, rejoined T0+60
    assert says(trace) == [REJOIN, Q0] and ctx.silence_due == T0 + 60 + TimingRules().qa_silence_s

def test_rejoin_with_new_speech_does_not_repeat():
    # vào in_coding; d = ctx.deadline (bài 1); left d-60, rejoined d+60
    # → says == [REJOIN, TIME_UP]; trace có agent_turn trigger problem_submitted; không có câu cũ

def test_rejoin_in_coding_after_review_question_keeps_silence_off():
    # vào in_coding, PartSubmitted ở s (bài 1, có câu hỏi lại R); left s+10, rejoined s+50
    # → says == [REJOIN, R]; ctx.silence_due is None

def test_rejoin_after_qa_opened_while_leaving_asks_first_question():
    # quiz deadline qd: left ở qd+1 (FSM mở hỏi đáp rồi vào disconnected trong cùng bước), rejoined qd+30
    # → state in_qa; says == [REJOIN]; trace có agent_turn trigger qa_start có text

def test_rejoin_after_coding_opened_while_leaving_reads_problem():
    # QA deadline + grace: left ở qa_deadline+121+1, rejoined +30 sau đó
    # → state in_coding; trace có agent_turn trigger problem_start có text; không có câu hỏi đáp cũ

def test_rejoin_skips_nudge_as_last_line():
    # cổng Interview trả chữ cho qa_silence ("Bạn còn đó không?"); tick tạo câu nhắc; left; rejoined
    # → says == [REJOIN, Q0] (không đọc lại câu nhắc)

def test_rejoin_during_qa_grace_keeps_silence_due():
    # qa_time_up True lúc vào lại → silence_due không bị đặt lại

def test_rejoin_too_late_has_no_rejoin_line():
    # left T0+10, rejoined T0+400 → awaiting_hr, không có Say(REJOIN)

def test_silence_nudge_fires_after_rejoin():
    # cổng Interview trả chữ cho qa_silence; rejoin rồi tick ở +qa_silence_s+1 → có request_agent_turn qa_silence
```

- [ ] **Step 2: Chạy test, FAIL.**
- [ ] **Step 3: Sửa `_rejoined`** đúng luật trên; thêm `REJOIN`.
- [ ] **Step 4: PASS**; `test/orchestrator` xanh; 19 kịch bản ĐẠT (kịch bản 05, 06 không kiểm lời nói; nếu kịch bản nào đỏ thì dừng báo).
- [ ] **Step 5: Ghi I32** vào `docs/interview-quyet-dinh.md` (repo đồ án), bảng "Đã chốt": "(người dùng chốt 2026-10-27, chọn 'Sửa trong FSM') Vào lại trong 5' ở hỏi đáp/làm bài: agent nói câu chào lại; nếu không có gì mới để nói thì đọc lại câu agent cuối và chạy lại đồng hồ im lặng (trừ khi đang chờ câu hỏi lại sau khi nộp). Trước đây FSM không hỏi lại và không nhắc im lặng sau khi vào lại." Ghi thêm: code chính của FSM nằm ở VoxHire từ 2026-10-27, bản trong repo đồ án là lưu trữ (R22). Sửa câu chữ dòng I30 và spec §2.1 cho khớp R1. Commit riêng trong repo đồ án.
- [ ] **Step 6: Commit (VoxHire)** `feat(orchestrator): I32 — vào lại thì hỏi lại câu đang dở`.

### Task 2: Dịch trace FSM thành hành động

**Files:**
- Create: `app/orchestrator/actions.py`
- Test: `test/orchestrator/test_actions.py`

**Interfaces:**
- Produces:
  - `END_STATES: frozenset[str]` = `{"evaluating", "awaiting_review", "awaiting_hr", "completed", "failed", "canceled"}`
  - `FAILED_LINE = "Xin lỗi, hệ thống đang gặp sự cố nên buổi phỏng vấn phải dừng tại đây. Cảm ơn bạn đã tham gia."` (R18)
  - `intro_line(phase: str, items: int, minutes: int) -> str | None`
  - `actions_from_trace(trace: list[dict]) -> list[dict]` — **thuần, không biết VoxHire**.

Luật cho **mỗi** phần tử trace, theo thứ tự:
1. `event.type == "agent_turn"` và `event.text` → `{"say": text}`.
2. `to == "in_coding"` và `from != "in_coding"` → `{"switch_mode": "code"}` (cả khi `from == "disconnected"`: màn hình về đúng phần sau khi vào lại).
3. Hiệu ứng theo thứ tự: `say` → `{"say": text}`; `part_intro` → `{"say": intro_line(...)}` nếu khác `None`; còn lại bỏ.
4. `to == "failed"` và `from != "failed"` → `{"say": FAILED_LINE}`.
5. `to ∈ END_STATES` và `from ∉ END_STATES` → `{"end": True}` (cả trace tối đa một, luôn cuối).

Câu giới thiệu *(Claude chọn)*: `qa` → `"Phần hỏi đáp có {items} câu, trong khoảng {minutes} phút."`; `coding`, `project` → `"Bây giờ là phần làm bài: {items} bài trong {minutes} phút. Đề đã hiện trên màn hình."`; `quiz` → `None` (agent không nói ở quiz).

- [ ] **Step 1: Viết test** (trace dựng tay đúng định dạng; helper `_e(frm, to, event, effects=())`):

```python
def test_quiz_intro_and_timer_warning_are_silent(): ...            # → []
def test_agent_turn_text_is_said_and_empty_turn_is_not(): ...      # → [{"say": "Câu 1?"}]
def test_entering_coding_switches_screen_before_intro():
    assert acts == [{"switch_mode": "code"}, {"say": "Bây giờ là phần làm bài: 1 bài trong 15 phút. Đề đã hiện trên màn hình."}, {"say": "Bài 1: ..."}]
def test_rejoin_into_coding_switches_screen(): ...                 # disconnected→in_coding [notify_hr, say REJOIN, say "Bài 1: ..."] → [switch_mode, say REJOIN, say "Bài 1: ..."]
def test_project_phase_uses_coding_intro(): ...
def test_thanks_comes_before_end_and_end_once(): ...               # → [{"say": "Cảm ơn bạn"}, {"end": True}]
def test_failed_says_failed_line_then_end(): ...
def test_awaiting_hr_ends(): ...
def test_real_trace_from_mock_session(): ...                       # Session mock: joined→precheck→part_submitted → có say câu đầu, không có câu quiz
```

- [ ] **Step 2: FAIL.** - [ ] **Step 3: Viết `actions.py`.** - [ ] **Step 4: PASS**, `test/orchestrator` xanh.
- [ ] **Step 5: Commit** `feat(orchestrator): dịch trace FSM thành hành động cho worker`.

### Task 3: Cổng live theo buổi

**Files:**
- Create: `app/orchestrator/adapters/live/session_ports.py`
- Test: `test/orchestrator/test_session_ports.py`

**Interfaces:**
- Produces:
  - `class LoggingNotifier` — `emit(self, interview_id: str, effect) -> None`: `logger.info("%s %s", interview_id, effect.model_dump_json())` (R17).
  - `live_session_ports() -> Ports` (không tham số, dùng được làm `PortsFactory`) — `mock_ports(LoggingNotifier())`; `ports.interview = LiveInterview(LlmClient(settings, Budget(settings.budget_usd), shared_call_logger()), InterviewRules(prompt_version="v7"))` (R1, R2). Keo muốn đổi assignment thì tự bọc `ports.assignment` sau khi gọi factory [R3#12].
  - `shared_call_logger() -> CallLogger` — tạo lười một lần cho cả process: `CallLogger(settings.log_path, log_content=settings.log_content)`.

- [ ] **Step 1: Test**: `live_session_ports()` trả `Ports` với `ports.interview` là `LiveInterview`, `ports.interview._rules.prompt_version == "v7"`; hai lần gọi → `ports.interview._client._budget` khác nhau, `ports.interview._client._logger` là cùng một object; `ports.notifier` là `LoggingNotifier`; gọi được khi env không có key.
- [ ] **Step 2: FAIL.** - [ ] **Step 3: Viết.** - [ ] **Step 4: PASS**, `test/orchestrator` xanh (gồm test boundary).
- [ ] **Step 5: Commit** `feat(orchestrator): cổng live theo buổi (v7, budget riêng, log chung)`.

### Task 4: SessionStore — khoá theo buổi, đồng hồ thật, mở lại sau restart

**Files:**
- Create: `app/orchestrator/sessions.py`
- Test: `test/orchestrator/test_sessions.py`

**Interfaces:**
- Consumes: Task 2; `Session` (`graph.py`); `EVENT_ADAPTER`; `TimingRules`.
- Produces:
  - `PortsFactory = Callable[[], Ports]`
  - `EventHook = Callable[[InterviewContext, dict], list[dict]]` — keo dùng để chèn sự kiện tiếp theo (K3). Nhận `ctx` **sau khi** áp sự kiện; các sự kiện trả về được gửi lần lượt, mỗi cái `ts` mới; không đệ quy (hook không chạy lại trên sự kiện nó sinh ra) [R3#10].
  - `ActionFilter = Callable[[InterviewContext, list[dict]], list[dict]]` — keo dùng để lọc hành động (K4). Nhận `ctx` **cuối cùng** (sau mọi follow-up) và toàn bộ hành động của lần gọi [R3#10].
  - `class SessionView(BaseModel)`: `interview_id: str`, `state: str`, `created: bool = False`, `actions: list[dict] = []`, `rejected: list[str] = []`.
  - `next_due(ctx: InterviewContext, rules: TimingRules) -> float | None` — min của các mốc sau, mốc nào không áp dụng thì bỏ: `ctx.deadline`; `ctx.silence_due` chỉ khi state ∈ {`in_qa`, `in_coding`} và `not (ctx.post_problem_open or ctx.qa_time_up)`; `ctx.deadline - rules.warn_before_s` chỉ khi state ∈ {`in_quiz`, `in_qa`, `in_coding`}, `not ctx.warned` và `not (ctx.post_problem_open or ctx.qa_time_up)`. Không có mốc → `None` (R16) [R3#5].
  - `class SessionStore`: `__init__(self, ports_factory: PortsFactory, checkpointer: BaseCheckpointSaver, clock: Callable[[], float] = time.time, rules: TimingRules | None = None, report_dir: Path | None = Path("logs/orchestrator-reports"), skip_idle_ticks: bool = True)`;
    thuộc tính công khai `ports_factory` (keo dùng để lấy cổng rồi bọc assignment);
    `async create(self, interview_id: str, request: InterviewRequest, ports: Ports | None = None) -> SessionView` (`ports` cho keo đưa cổng đã bọc; `None` → `ports_factory()`; `request.scheduled_at` đặt lại = `clock()`; `Session.create(..., Variant.V3, ports, rules, checkpointer)`) [R3#11];
    `async send(self, interview_id: str, event: dict, *, follow_up: EventHook | None = None, action_filter: ActionFilter | None = None) -> SessionView`;
    `async get(self, interview_id: str) -> SessionView`.
  - Lỗi: buổi không có → `KeyError`; sự kiện sai / nội bộ → `ValueError`.

Cách làm:
- Khoá theo buổi tạo **lười trong coroutine** [Rv32]; `create`, `send`, `get` đều lấy khoá [Rv15].
- `create`: đã có (cache hoặc `checkpointer` có state cho `thread_id`) → `created=False`. Chưa có → `Session.create(...)` trong `asyncio.to_thread`.
- `send`: ghi đè `ts = clock()`; `EVENT_ADAPTER.validate_python` (lỗi → `ValueError`); `tick` khi `skip_idle_ticks` và (`next_due` là `None` hoặc `clock() < next_due`) → view hiện tại, `actions=[]`, không gọi FSM; còn lại `trace = await asyncio.to_thread(session.send, ev)` (dùng giá trị trả về [Rv16]). Có `follow_up`: với mỗi `extra` trong `follow_up(ctx, event)` → gửi tiếp (đóng dấu `ts` mới), nối trace. `actions = actions_from_trace(trace)`; có `action_filter` → lọc. `rejected` = các `rejected` khác `None`.
- Không có trong cache khi `send`/`get` → `checkpointer` không có state → `KeyError` [Rv14]; có → `Session.attach(id, ports_factory(), checkpointer, rules)`.
- Sau mỗi `send`: state tới `completed`/`awaiting_review` và chưa có file → ghi `ctx.report` (hoặc `ctx.evaluation`) ra `report_dir/{id}.json` (`report_dir=None` thì không ghi); state ∈ `END_STATES` → bỏ buổi khỏi cache (lần sau attach lại; sự kiện lạ tới buổi đã xong vẫn trả view, không giữ trong cache) (R17) [Rv27, R3#19].

- [ ] **Step 1: Viết test.** Fixture: `FakeClock` đặt trong `test/orchestrator/factories.py` (dùng lại ở Task 5, 6): `__init__(self, t: float = 1_700_000_000.0)`, `__call__()`, `advance(s)` [Rv32, R3#11]; `factory = mock_ports`; `MemorySaver`; mọi store trong test dùng `report_dir=tmp_path` hoặc `None` (không ghi vào repo); `REQ = make_request(SeniorityLevel.junior)`; `TextOnSilence` (cổng Interview: câu hỏi đánh số, `qa_silence` → `"Bạn còn đó không?"`); `SlowInterview` (`time.sleep(0.2)`, đếm đồng thời).

```python
async def test_create_twice_does_not_recreate(store): ...
async def test_scheduled_at_is_server_clock(store, clock): ...       # request.scheduled_at=0 → ctx.request.scheduled_at == clock()
async def test_join_flow_reaches_first_question(store): ...          # joined, precheck, part_submitted → in_qa; actions[-1] là say
async def test_ts_in_body_is_overwritten(store, clock): ...
async def test_silence_tick_nudges(store_silence, clock): ...        # advance(21), tick → say "Bạn còn đó không?"
async def test_qa_time_up_switches_screen(store, clock): ...         # t+720: không switch_mode; t+841: actions[0] == {"switch_mode": "code"}
async def test_events_of_one_session_run_one_at_a_time(store_slow):  # hai candidate_spoke "A","B" cùng lúc [Rv8]
    assert slow.max_concurrent == 1 and candidate_texts == ["A", "B"]
async def test_two_sessions_run_in_parallel(store_slow): ...         # i1 ‖ i2 → slow.max_concurrent == 2 (không đo giờ)
async def test_restart_attaches_from_checkpoint(saver, clock): ...
async def test_rejoin_uses_fsm_rule(store, clock): ...               # left, advance(100), rejoined → in_qa, actions == [{"say": REJOIN}, {"say": Q0}]
async def test_rejoin_after_window_ends(store, clock): ...           # left, advance(301), rejoined → awaiting_hr, actions == [{"end": True}]
async def test_unknown_session_raises_key_error(store): ...
async def test_bad_or_internal_event_is_value_error(store): ...
async def test_idle_tick_is_skipped(store, clock): ...               # số checkpoint không tăng
async def test_review_window_ticks_are_skipped(store, clock): ...   # sau khi nộp bài (post_problem_open), tick mỗi 1 s trong 120 s → chỉ tick ở mốc post_problem_cap được xử lý
async def test_tick_skipping_is_equivalent(): ...                    # cùng chuỗi sự kiện (tick 1 s suốt buổi, có trả lời + im lặng + rời/vào lại) qua skip_idle_ticks True/False → actions nối lại và ctx cuối (bỏ ts) giống hệt
async def test_follow_up_and_filter_hooks(store): ...                # follow_up trả 2 sự kiện → được gửi tiếp; action_filter bỏ say → không có say
async def test_report_written_on_completion(store, clock, tmp_path): ...
async def test_ended_session_is_evicted(store, clock): ...          # sau completed: không còn trong cache; get vẫn trả "completed"
```

- [ ] **Step 2: FAIL.** - [ ] **Step 3: Viết `sessions.py`.** - [ ] **Step 4: PASS**; `test/orchestrator` xanh; 19 kịch bản ĐẠT.
- [ ] **Step 5: Commit** `feat(orchestrator): SessionStore — khoá theo buổi, đồng hồ thật, attach sau restart, bỏ tick rảnh`.

**⏸ Dừng sau Phần A: báo người dùng.**

---

# Phần B — Server HTTP + keo VoxHire

### Task 5: Server HTTP theo hợp đồng + checkpoint Postgres

**Files:**
- Create: `app/orchestrator/serve.py`
- Modify: `requirements.txt` (+ `langgraph-checkpoint-postgres==3.2.0`, `psycopg[binary]==3.3.6`, `psycopg-pool==3.3.3`), `pytest.ini` (marker `postgres`; `addopts = -m 'not live and not postgres'`)
- Test: `test/orchestrator/test_serve.py`

**Interfaces:**
- Consumes: Task 3, Task 4. (Keo nối ở Task 6.)
- Produces: các endpoint của mục "Hợp đồng API"; `build_app(store: SessionStore, *, glue: bool = False, on_shutdown: Callable[[], None] | None = None) -> FastAPI`; `postgres_checkpointer(dsn: str) -> tuple[PostgresSaver, ConnectionPool]`; `main() -> None`.

- `POST /sessions` body `request` → `store.create(id, InterviewRequest(**request, scheduled_at=0))`; body `voxhire_detail` khi `glue=False` → 422 `"voxhire_detail chỉ nhận khi ORCHESTRATOR_VOXHIRE_GLUE=1"`; có cả hai hoặc không có cái nào → 422.
- `KeyError` → 404; `ValueError` → 422.
- `main()`: env `ORCHESTRATOR_DSN` (rỗng → `MemorySaver` + `logging.warning`), `ORCHESTRATOR_HOST` (`0.0.0.0`), `ORCHESTRATOR_PORT` (`8002`), `ORCHESTRATOR_VOXHIRE_GLUE` (`"1"` → bật); `SessionStore(live_session_ports, saver)`.
- `postgres_checkpointer`: kết nối `autocommit=True` chạy `CREATE SCHEMA IF NOT EXISTS orchestrator`; `ConnectionPool(dsn, open=True, kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row, "options": "-c search_path=orchestrator"})` [Rv26]; `PostgresSaver(pool)`; `.setup()`; đóng pool trong lifespan. Không log DSN.

- [ ] **Step 1: Cài đúng 3 gói** [Rv28]: `uv pip install -p .venv/bin/python "langgraph-checkpoint-postgres==3.2.0" "psycopg[binary]==3.3.6" "psycopg-pool==3.3.3"`; `.venv/bin/python -c "import langgraph.checkpoint.postgres, psycopg_pool"`; `langgraph-checkpoint` vẫn 4.3.1.
- [ ] **Step 2: Viết test** (`TestClient(build_app(SessionStore(mock_ports, MemorySaver(), FakeClock())))`):

```python
def test_health(client): ...
def test_create_by_contract_then_events(client): ...   # {"interview_id","request":{...junior...}} → scheduled; candidate_joined → precheck; GET → precheck
def test_create_twice(client): ...
def test_glue_body_rejected_when_glue_off(client): ... # voxhire_detail → 422
def test_both_or_neither_body_422(client): ...
def test_unknown_session_404(client): ...
def test_internal_or_bad_event_422(client): ...
@pytest.mark.postgres
def test_postgres_round_trip(): ...                    # env ORCHESTRATOR_TEST_DSN, thiếu thì skip; restart giữ buổi; bảng checkpoints ở schema orchestrator
```

- [ ] **Step 3: FAIL.** - [ ] **Step 4: Viết `serve.py`.** - [ ] **Step 5: PASS**; danh sách đỏ toàn bộ không thêm.
- [ ] **Step 6: Khởi động thật**: `ORCHESTRATOR_PORT=8012 .venv/bin/python -m app.orchestrator.serve` chạy nền; `curl -s localhost:8012/health`; `POST /sessions` theo hợp đồng → `scheduled`; tắt.
- [ ] **Step 7: Commit** `feat(orchestrator): serve.py — HTTP API theo hợp đồng + checkpoint Postgres`.

### Task 6: Keo VoxHire tạm (một file) + tài liệu hợp đồng cho team

**Files:**
- Create: `app/orchestrator/adapters/voxhire.py`
- Modify: `app/orchestrator/serve.py` (nối keo khi `glue=True`)
- Create: `../docs/orchestrator/hop-dong-api.md`; Modify: `../docs/orchestrator/de-xuat-be-fe.md` (B8 trỏ sang hợp đồng; thêm cột "xoá keo nào"), `../docs/orchestrator/luong-can-refactor.md` (L1 nhắc JD/CV gốc)
- Test: `test/orchestrator/test_voxhire_glue.py`

**Interfaces:**
- Consumes: Task 4 (`EventHook`, `ActionFilter`, `SessionStore`); `InterviewRequest`, `HrOverrides`, `ProblemSpec`, `CodingProblem`, `Difficulty`, `SeniorityLevel`; `LEVEL_DEFAULTS`; `AssignmentPort`; `live_session_ports` (Task 3).
- Produces (mỗi khối có chú thích `# KEO TẠM — xoá khi: ...` theo bảng K1–K4):
  - K1 `request_from_detail(detail: dict, default_level: SeniorityLevel) -> InterviewRequest`; `level_from_detail(detail: dict, default: SeniorityLevel) -> SeniorityLevel`.
  - K2 `problems_from_detail(detail: dict) -> list[CodingProblem]`; `class VoxHireAssignment(base: AssignmentPort, problems: list[CodingProblem])` — `assign` gọi `base.assign` rồi `model_copy(update={"problems": problems, "source": "voxhire"})` khi có đề; `request_from_detail` đặt `overrides=HrOverrides(problems=[ProblemSpec(difficulty=<đề>, minutes=<mặc định cấp ở cùng vị trí, hết thì bài cuối>)])` khi có đề.
  - `async create_from_detail(store: SessionStore, interview_id: str, detail: dict, default_level: str) -> SessionView` — `ports = store.ports_factory(); ports.assignment = VoxHireAssignment(ports.assignment, problems)` (**luôn** bọc: có đề → `source="voxhire"`, không có đề → giữ đề giả và `source="voxhire-no-problem"`) rồi `store.create(..., ports=ports)` [R3#12, R3#14, R3#4].
  - K3 `follow_up(ctx: InterviewContext, event: dict) -> list[dict]` — theo **state sau sự kiện** [R3#13]: `precheck` → `[{"type": "precheck_result", "passed": True, "consent": True, "detail": "auto (keo K3)"}, {"type": "part_submitted"}]`; `in_quiz` → `[{"type": "part_submitted"}]`; còn lại `[]`. Đồng ý ghi hình và điểm quiz 0/N là dữ liệu do keo tạo — ghi rõ trong `hop-dong-api.md` và trong file báo cáo log (trường `glue_notes`) [R3#15].
  - K4 `action_filter(ctx: InterviewContext, actions: list[dict]) -> list[dict]` — `ctx.assignment.source == "voxhire-no-problem"` và `ctx.state == "in_coding"` → bỏ mọi `say`; còn lại giữ. Giới hạn: buổi cognitive im lặng ~34' phần làm bài (ghi vào tài liệu) [R3#15].

`detail` = JSON `InterviewDetail` (`candidate_name`, `position`, `plan.interview_brief`, `plan.assignment_brief`, `cv_fields.summary/skills/experience/education`, `assignment`, `level` nếu có). JD = các phần ghép bằng `"\n"`, bỏ rỗng; CV tương tự; rỗng hết → JD = `position`, CV = `""`. `candidate_name`/`position` rỗng → `"Ứng viên"`. Độ khó không phân biệt hoa thường, lạ → `medium`. Không có đề code → `[]`, `overrides=None`, `logging.warning`.

`serve.py` khi `glue=True`: `POST /sessions` với `voxhire_detail` → `create_from_detail(...)`; `POST /sessions/{id}/events` truyền `follow_up=voxhire.follow_up`, `action_filter=voxhire.action_filter`. Import `adapters.voxhire` chỉ trong nhánh `glue`.

- [ ] **Step 1: Viết test** — fixture `DETAIL` theo đúng `InterviewDetail` (không có `jd_text`/`cv_text`; `plan.interview_brief = "Hỏi về Python, FastAPI và PostgreSQL."`; `cv_fields.skills = ["Python", "SQL"]`; `assignment` coding "Two Sum" difficulty "Medium"):

```python
def test_k1_request_from_brief_and_cv_fields(): ...     # "FastAPI" in jd, "Python" in cv, level junior, overrides.problems == [medium 15]
def test_k1_skills_found_by_mock_planning(): ...        # {"python","fastapi","postgresql"} <= tên kỹ năng (không rơi về "programming")
def test_k1_level_rules(): ...                          # intern nhận; manager → default; thiếu → default
def test_k1_missing_plan_and_cv_fields(): ...           # jd == position, cv == ""
def test_k2_session_uses_voxhire_problem(): ...         # title "Two Sum", source "voxhire"
def test_k2_cognitive_falls_back_to_mock_problems(): ...
def test_k3_join_auto_advances_to_qa(): ...             # client glue: candidate_joined → state in_qa, actions có say câu đầu
def test_k3_other_events_untouched(): ...
def test_k4_mutes_coding_says_without_voxhire_problem(): ... # cognitive: vào in_coding → có switch_mode, không có say; THANKS cuối buổi vẫn có
def test_k4_keeps_says_with_voxhire_problem(): ...
def test_k4_leaves_contract_sessions_alone(): ...       # glue bật, buổi tạo theo hợp đồng → phần làm bài vẫn có say
def test_glue_is_isolated(): ...                        # duyệt AST mọi file trong app/: chỉ serve.py import adapters.voxhire (bắt cả `from app.orchestrator.adapters import voxhire`) [R3#16]
```

- [ ] **Step 2: FAIL.** - [ ] **Step 3: Viết `voxhire.py`, nối vào `serve.py`.** - [ ] **Step 4: PASS**; `test/orchestrator` xanh.
- [ ] **Step 5: Tài liệu team** `docs/orchestrator/hop-dong-api.md`: hợp đồng API, danh sách sự kiện ngoài + trường, danh sách hành động, bảng K1–K4 ↔ requirement; cập nhật hai file đề xuất trỏ sang.
- [ ] **Step 6: Commit** `feat(orchestrator): keo VoxHire tạm (K1–K4) + hợp đồng API cho team`.

**⏸ Dừng sau Phần B: báo người dùng.**

---

# Phần C — Worker giọng nói (tai và miệng)

### Task 7: Client + driver phía worker

**Files:**
- Create: `app/agents/interview/orchestrator_path.py`
- Modify: `app/infra/backend_client.py` — `async switch_mode(self, interview_id: str, mode: str) -> bool` (`POST {base}/{id}/switch-mode`, `params={"mode": mode}`; lỗi → `False` + log)
- Test: `test/interview/unit/test_orchestrator_path.py`

**Interfaces:**
- Consumes: hợp đồng API; `END_STATES` từ `app.orchestrator.actions`.
- Produces:
  - `APOLOGY = "Xin lỗi, mình gặp chút trục trặc. Bạn nói lại giúp mình nhé?"` *(Claude chọn)*
  - `class OrchestratorUnavailable(Exception)`
  - `class OrchestratorClient`: `__init__(self, base_url: str, timeout: float = 75.0)` (R15); `async create_session(self, body: dict) -> dict`; `async send(self, interview_id: str, event: dict) -> dict`.
  - `class OrchestratorDriver`: `__init__(self, client, backend, interview_id: str, *, max_failures: int, unreachable_s: float, reminding: asyncio.Event, user_busy: Callable[[], bool], clock: Callable[[], float] = time.monotonic)`; thuộc tính `session` gán sau;
    `async start(self, body: dict) -> dict` — `create_session`, 2 lần cách 1 s, vẫn lỗi → `OrchestratorUnavailable` (R12);
    `async bootstrap(self, view: dict) -> None`; `async on_candidate_turn(self, text: str) -> None`; `async tick_once(self) -> None`; `async on_session_closed(self) -> None`; `def mark_ended(self) -> None`; `ended: bool`.

Hành vi (worker **không** biết luật FSM; chỉ gửi sự kiện và làm theo hành động):
- Một khoá gửi cho mọi `client.send` [Rv22]; một khoá chạy cho `run(actions)`.
- `run(actions)`: tuần tự; `say` → chờ khi `reminding` bật, `await session.say(t, allow_interruptions=True).wait_for_playout()` (R7, R19), `RuntimeError` → log, dừng [Rv21]; `switch_mode` → `backend.switch_mode`; `end` → `ended = True`, `backend.end_interview` (một lần).
- `bootstrap(view)` theo `view["state"]`:
  - `scheduled` → `candidate_joined`; `run` phản hồi (keo K3 phía server tự cho qua precheck/quiz; khi F2/F3 xong, FE gửi các sự kiện đó).
  - `precheck` / `in_quiz` → không gửi gì (chờ FE / keo).
  - `disconnected` → `candidate_rejoined`; `run` phản hồi (FSM I32 lo câu chào + hỏi lại; translator lo `switch_mode`).
  - `in_qa` / `in_coding` (worker cũ chết, R20) → `candidate_left` rồi `candidate_rejoined`; `run` hành động của **cả hai** phản hồi theo thứ tự.
  - state ∈ `END_STATES` → `run([{"end": True}])`.
- `on_candidate_turn(text)`: `ended` hoặc chữ rỗng → bỏ. `candidate_spoke`; thành công → reset đếm, `run`; lỗi → đếm; ≤ `max_failures` → `say APOLOGY`; > → `run([{"end": True}])` (R6).
- `tick_once()`: `ended` hoặc `user_busy()` → bỏ (R7). `tick`; thành công → reset mốc lỗi, `run`; lỗi liên tục ≥ `unreachable_s` → `run([{"end": True}])`.
- `on_session_closed()`: chưa `ended` → `candidate_left` (lỗi bỏ qua); rồi `ended = True`.
- `mark_ended()`: `ended = True`, không gọi backend (R14).
- Bất biến R21: sau mỗi phản hồi (bootstrap, lượt nói, tick, rejoined), `state ∈ END_STATES` và chưa `ended` → `run([{"end": True}])`.
- `on_reconnected()`: gửi `candidate_rejoined`, chạy hành động (dùng cho rớt mạng không tải trang, R13).

- [ ] **Step 1: Viết test** (`FakeClient` trả phản hồi theo kịch bản — phản hồi vào lại **lấy từ `actions_from_trace` trên trace thật** của Session mock đã có luật I32 [Rv2]; `FakeSession`; `FakeBackend`):

```python
async def test_start_retries_then_raises_unavailable(): ...
async def test_fresh_bootstrap_sends_joined_only(): ...            # client.events == [{"type": "candidate_joined"}]
async def test_rejoin_runs_server_actions_once(): ...              # disconnected → [candidate_rejoined]; said == [REJOIN, Q0]; không switch_mode
async def test_rejoin_into_coding_switches_once(): ...             # calls == [("switch_mode","code")]
async def test_worker_restart_mid_session(): ...                   # view in_qa → events == [candidate_left, candidate_rejoined]; hành động của cả hai phản hồi đều chạy
async def test_worker_restart_after_session_expired_ends(): ...    # phản hồi left mang THANKS + end, rejoined bị reject → say THANKS, end đúng một lần (R21)
async def test_reconnect_sends_rejoined(): ...                     # on_reconnected → candidate_rejoined, chạy hành động
async def test_rejoin_too_late_ends(): ...
async def test_says_allow_interruptions(): ...
async def test_say_is_played_out_before_end(): ...                 # ["say:Cảm ơn", "playout", "end"]
async def test_say_waits_while_reminding(): ...
async def test_say_after_close_does_not_raise(): ...
async def test_turn_failures(): ...                                # lỗi ×4 → said == [APOLOGY]*3, calls == [("end",)]
async def test_success_resets_failure_count(): ...
async def test_no_tick_while_candidate_speaking(): ...
async def test_tick_outage_ends_after_unreachable_s(): ...
async def test_external_end_stops_forwarding(): ...
async def test_left_sent_when_candidate_drops(): ...
async def test_left_not_sent_after_own_end(): ...
async def test_events_are_sent_in_order(): ...
```

- [ ] **Step 2: FAIL.** - [ ] **Step 3: Viết.** - [ ] **Step 4: PASS**; danh sách đỏ không thêm.
- [ ] **Step 5: Commit** `feat(interview-worker): client + driver chạy hành động của Orchestrator`.

### Task 8: Nối vào worker LiveKit

**Files:**
- Modify: `app/config.py`, `../configs/ai-services.yml`, `app/agents/interview/agent.py`
- Test: `test/interview/integration/test_orchestrator_wiring.py`

**Interfaces:**
- Produces:
  - `Settings`: `orchestrator_url: str = "http://localhost:8002"`, `orchestrator_languages: list[str] = ["vi"]`, `orchestrator_default_level: str = "junior"`, `orchestrator_max_failures: int = 3`, `orchestrator_unreachable_s: int = 60`, `orchestrator_fallback_legacy: bool = True` (cùng khoá + chú thích trong `ai-services.yml`).
  - `uses_orchestrator(language: str | None, languages: list[str]) -> bool` — tiền tố, không phân biệt hoa thường; `None` → `False`.
  - `class OrchestratorVoiceAgent(Agent)`: `__init__(self, on_turn)` → `super().__init__(instructions="")`; `on_user_turn_completed` tạo task `on_turn(new_message.text_content or "")`, giữ tham chiếu [Rv21].
  - `_build_orchestrator_session(config: SessionConfig) -> AgentSession` — `stt`, `tts`, `vad`, `turn_handling`; không `llm`, không `mcp_servers`.
  - `_wire_transcript(..., clock: PacingClock | None, *, record_candidate: bool = True) -> Callable[[str, str], None]` — trả `record(role, text)` dùng chung `flush_lock` [Rv9]; luồng cũ gọi như cũ.
  - `_wire_end_control(ctx, closed, on_end=None)`, `_wire_proctoring(..., on_end=None)` — gọi `on_end()` khi kết thúc từ VoxHire (R14); mặc định `None` giữ hành vi cũ.

`entrypoint`, nhánh `metadata["interview_id"]`, **trước** `prepare_session` [Rv23]: `language = (metadata.get("config") or {}).get("language")`; `uses_orchestrator(...)` → `handled = await _run_orchestrator_session(ctx, metadata, backend)`; `True` → `return`; `False` → log cảnh báo, đi tiếp luồng cũ y như hiện nay (R12; `orchestrator_fallback_legacy=False` thì gọi `end_interview` rồi `return`).

`_run_orchestrator_session(ctx, metadata, backend) -> bool`:
1. `config = SessionConfig.from_metadata(metadata)`; `detail = await backend.fetch_interview_context(id)`.
2. `body = {"interview_id": id, "voxhire_detail": detail, "default_level": settings.orchestrator_default_level}` — **chỗ duy nhất phía worker gửi dữ liệu VoxHire thô**, chú thích `# KEO TẠM — xoá khi: B8 (BE tạo buổi theo hợp đồng; worker chỉ gửi {"interview_id"} và nhận buổi đã có)`.
3. `view = await driver.start(body)`; `OrchestratorUnavailable` → `return False` (chưa dựng gì của LiveKit).
4. `session = _build_orchestrator_session(config)`; `driver.session = session`; `record = _wire_transcript(session, backend, id, TranscriptLog(), None, record_candidate=False)`.
5. `on_turn(text)`: `record("candidate", text)`, `await driver.on_candidate_turn(text)`.
6. `closed`, `reminding` = `asyncio.Event()`; `_wire_proctoring(..., on_end=driver.mark_ended)`; `_wire_end_control(ctx, closed, on_end=driver.mark_ended)`; `session.on("close")` → `closed.set()`; `ctx.room.on("participant_disconnected")` (không phải `agent-*`) mà phiên chưa đóng → `driver.on_session_closed()` (gửi `candidate_left`), tạm dừng tick, bắt đầu đếm `rejoin_window_s`; `ctx.room.on("participant_connected")` (không phải `agent-*`) trong cửa sổ → `driver.on_reconnected()`, tick lại; hết cửa sổ → `closed.set()` (R13) [R3#3].
7. `await ctx.connect()`; `await session.start(agent=OrchestratorVoiceAgent(on_turn), room=ctx.room)`; `await driver.bootstrap(view)`.
8. `user_busy` = `session.user_state == "speaking"` hoặc ngừng nói < 3 s (theo `user_state_changed`).
9. Vòng tới khi `closed` hoặc `driver.ended`: `await driver.tick_once()`; chờ 1 s (thoát ngay khi `closed`).
10. Rời phòng **trước** (`ctx.shutdown()`, hàm thường) rồi `await asyncio.wait_for(driver.on_session_closed(), 10)` nếu chưa gửi (bỏ qua timeout); `return True` (R13) [R3#18].

- [ ] **Step 1: Viết test**:

```python
def test_switch_by_language(): ...                                         # vi, VI-vn → True; en, None → False
async def test_voice_agent_forwards_final_turn(): ...
def test_orchestrator_session_has_no_llm(monkeypatch): ...
async def test_orchestrator_path_never_builds_pacing_clock(monkeypatch): ...
async def test_bootstrap_failure_falls_back_to_legacy(monkeypatch): ...   # start ném OrchestratorUnavailable → False, chưa build AgentSession
async def test_close_leaves_room_then_sends_left(monkeypatch): ...  # shutdown trước, candidate_left sau
async def test_network_drop_keeps_job_and_rejoins(monkeypatch): ... # participant_disconnected (phiên còn mở) → left; participant_connected → rejoined; không shutdown
async def test_network_drop_window_expires_leaves(monkeypatch): ...
async def test_control_end_marks_driver_ended(): ...
def test_transcript_record_posts_each_turn_once(): ...
def test_settings_defaults(): ...
```

- [ ] **Step 2: FAIL.** - [ ] **Step 3: Sửa.** - [ ] **Step 4: PASS**; danh sách đỏ không thêm; `test/orchestrator` xanh.
- [ ] **Step 5:** `.venv/bin/python -c "import app.agents.interview.agent"`.
- [ ] **Step 6: Commit** `feat(interview-worker): công tắc ngôn ngữ — vi đi qua Orchestrator`.

**⏸ Dừng sau Phần C: báo người dùng.**

---

# Phần D — Chạy cùng stack VoxHire

### Task 9: Docker Compose + tài liệu chạy

**Files:** `../docker-compose.yml`, `../docker-compose.cpu.yml`, `__document__/orchestrator.md`, `README.md`.

Service `orchestrator` (hai file): `build` như `ai-services`; `command: python -m app.orchestrator.serve`; `restart: unless-stopped`; `env_file` `./.env` + `./ai-services/.env` (`required: false`); `environment`: `VOXHIRE_REPO_ROOT: /app`, `ORCHESTRATOR_PORT: 8002`, `ORCHESTRATOR_VOXHIRE_GLUE: "1"` (chú thích: tắt khi team xong B1, B3, B8, F2, F3, D3), `ORCHESTRATOR_DSN: postgresql://${POSTGRES_USER}:${POSTGRES_PASSWORD}@postgres:5432/${POSTGRES_DB}` (chú thích: mật khẩu có `@ : /` phải URL-encode); `ports: "${ORCHESTRATOR_PORT:-8002}:8002"`; `volumes: ./configs:/app/configs:ro`, `./ai-services/logs:/app/logs` (thư mục do container tạo thuộc root); healthcheck `http://127.0.0.1:8002/health` [Rv25]; `depends_on: postgres: condition: service_healthy`; network `voxhire`. `docker-compose.cpu.yml`: thêm `deploy.resources.limits` như `ai-services`, sửa chú thích tổng CPU. `interview-agent`: chỉ thêm `ORCHESTRATOR_URL: http://orchestrator:8002`. `deploy/docker-compose.gpu.yml` không sửa (R12) — ghi vào tài liệu.

- [ ] **Step 1: Sửa hai file.** - [ ] **Step 2:** `docker compose -f docker-compose.yml config -q && docker compose -f docker-compose.cpu.yml config -q` (không có docker → parse YAML).
- [ ] **Step 3: `__document__/orchestrator.md`**: 3 tầng (lõi / tay chân / keo), cách chạy, biến env, bảng K1–K4, giới hạn lát 1 (R7, R8, R15, R19, R20 thời gian worker chết, K3 dữ liệu do keo tạo, K4 im lặng ~34', buổi `scheduled` cũ có thể bị huỷ vì vắng mặt nếu job đầu chết trước khi ứng viên vào [R3#21], §2.5b). README 3–5 dòng trỏ tới.
- [ ] **Step 4: Commit** `chore(compose): service orchestrator + tài liệu chạy`.

### Task 10: [D2 đã chốt 01/11 — phần AI làm theo plan riêng] Số bài và cách kết thúc phần làm bài

Không làm gì. Khi chốt (D2): nối nút **Nộp** (`/submit-assignment`) → `part_submitted` (BE gửi theo hợp đồng, không qua keo), bỏ K2 nếu B3 xong.

### Task 11: Thử thật end-to-end (người dùng chạy)

- [ ] `docker compose up --build`; `curl localhost:8002/health`.
- [ ] Buổi `vi`: câu giới thiệu hỏi đáp + câu hỏi đầu bám kỹ năng JD/CV (không phải "programming"); không có lời chào cũ.
- [ ] Trả lời dài > 25 s: không bị nhắc chen; nói chen khi agent đang hỏi: lượt nói vẫn được nhận; im 20 s → có câu nhắc.
- [ ] Tải lại trang (nhanh < 5 s và ~1 phút): agent mới nói câu chào lại + câu đang dở, đúng một lần; im 20 s sau đó → có câu nhắc (I32).
- [ ] Rớt mạng > 30 s rồi có mạng lại, **không** tải trang: cùng agent nói câu chào lại + câu đang dở (R13).
- [ ] Tắt worker giữa buổi (`docker compose restart interview-agent`), ứng viên tải lại: buổi tiếp tục (R20); để quá lâu → agent cảm ơn và kết thúc (R21).
- [ ] Hết giờ hỏi đáp → sang màn làm bài, giới thiệu; hỏi về đề → trả lời theo đề trên màn hình, không đưa lời giải.
- [ ] Hết giờ làm bài → cảm ơn, rời phòng, VoxHire tạo báo cáo; `logs/orchestrator-reports/<id>.json` có.
- [ ] Tắt service `orchestrator`, mở buổi `vi` mới → luồng cũ (R12). Buổi `en` → luồng cũ.
- [ ] `psql`: checkpoint ở schema `orchestrator`, không tăng mỗi giây khi buổi im; `logs/llm-calls.jsonl` không có key.

**⏸ Dừng sau Phần D: báo người dùng, hỏi push.**
