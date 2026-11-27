# D2 phía AI — phần làm bài nhiều bài: Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Làm xong phần việc phía AI của D2 (mục 5 của spec) để team BE/FE cắm vào: một luật chọn loại bài / số bài, sinh đề nhiều bài, nhận code PROJECT, giao câu agent sinh ra từ sự kiện của backend cho worker, lệnh giao diện chuyển bài.

**Architecture:** Luật (cấp, vị trí, ghi đè HR) → loại bài + danh sách `ProblemSpec` nằm ở **một** hàm trong `app/orchestrator/config.py`; Orchestrator (`directive_for`) và Assignment (`/generate`) cùng gọi nó. Sự kiện backend gửi (`code_snapshot`, `code_run`, `part_submitted`, …) không trả hành động cho backend mà xếp vào hộp thư của buổi trong `SessionStore`; lần gọi kế của worker (thường là `tick`) nhận chúng trước hành động mới. Lệnh giao diện là hành động mới `{"ui": {...}}`, worker gọi `POST /interviews/{id}/ui-command` (B4) và tự tắt khi backend chưa có endpoint.

**Tech Stack:** Python 3.12, FastAPI, pydantic v2, LangGraph (đã có), httpx, Microsoft Agent Framework (Assignment agent sẵn có), pytest (asyncio_mode=auto).

**Spec:** `docs/orchestrator/yeu-cau-phan-lam-bai.md` (mục 1 luật, mục 2 luồng, mục 5 phía AI). Hợp đồng: `docs/orchestrator/hop-dong-api.md`.

## Global Constraints

- Nhánh `feat/ai-orchestrator`; không đụng `main`; không push (người dùng duyệt từng lần push).
- Không sửa `backend/`, `frontend/`. Không sửa `app/orchestrator/runner.py`, `graph.py`, `app/agents/interview_core/`, `app/llm/`.
- `app/orchestrator/fsm.py` chỉ sửa đúng hai chỗ: lời gọi `directive_for` (Task 1) và `_snapshot` (Task 2).
- **Luật keo** giữ như lát 1: code biết hình dạng dữ liệu VoxHire chỉ nằm trong `app/orchestrator/adapters/voxhire.py`, mỗi khối có `# KEO TẠM — xoá khi: <mã>`. Ngoài `serve.py`, không file nào import `adapters.voxhire`.
- Đường tiếng Anh (luồng cũ) giữ nguyên hành vi. Tham số mới của hàm dùng chung có mặc định giữ hành vi cũ. `/generate` khi **không** có `level` hoặc `track == "nontech"` trả đúng như hiện nay (thêm `problems` = `[coding]` hoặc `[]`).
- Luật trong spec, chép nguyên: intern 2 bài DSA dễ + dễ × 15'; junior 2 bài DSA dễ + vừa × 15'; mid 1 bài vừa 30'; senior 1 bài khó 30'; mid/senior có tên vị trí chứa `frontend`, `front-end`, `full-stack`, `fullstack`, `react` (không phân biệt hoa thường) → PROJECT, còn lại DSA; HR ghi đè loại bài được; trợ lý AI bật đúng khi PROJECT.
- Khoá API chỉ ở `.env`; không vào log, test, commit.
- Code AI theo quy ước đồ án: chú thích ngắn như file xung quanh, `(Claude chọn)` cạnh lựa chọn của Claude.
- Lệnh test (từ `ai-services/`):
  - Orchestrator: `.venv/bin/python -m pytest test/orchestrator -q` — baseline **514 passed**, phải giữ xanh.
  - Worker: `.venv/bin/python -m pytest test/interview -q` — baseline **154 passed**.
  - Toàn bộ: `.venv/bin/python -m pytest -q --continue-on-collection-errors` — trước Task 1 lưu danh sách đỏ vào ledger (`... 2>&1 | grep -E "^(FAILED|ERROR)" > baseline-red.txt`); sau mỗi task danh sách đỏ không thêm dòng.
  - Kịch bản: `.venv/bin/python -m app.orchestrator.run --all --quiet` → 19 dòng `ĐẠT`.

## Review Focus

1. Câu agent từ sự kiện backend không bao giờ bị nói hai lần, cũng không mất khi worker gọi ngay sau đó (kể cả `tick` bị bỏ qua vì rảnh). Test: Task 3 `test_backend_event_actions_go_to_outbox`, `test_idle_tick_still_drains_outbox`, `test_outbox_drains_once`.
2. Sự kiện backend tới khi buổi đã kết thúc hoặc chưa có worker (hộp thư không phình mãi). Test: Task 3 `test_outbox_dropped_when_session_ends`.
3. Backend chưa có `ui-command` (B4 chưa làm) → buổi vẫn chạy, không spam log mỗi bài. Test: Task 4 `test_ui_command_404_disables_ui_for_session`.
4. Tên vị trí lạ hoặc rỗng, cấp `manager`, HR ghi đè PROJECT cho intern với 2 bài → luật không vỡ validator `AssignmentDirective` (PROJECT tối đa 2 bài). Test: Task 1 `test_coding_plan_edge_positions`, `test_project_override_keeps_directive_valid`.
5. Một lời gọi sinh đề trong N lời gọi song song lỗi → `/generate` vẫn trả lỗi rõ (không trả đề thiếu bài). Test: Task 6 `test_one_failed_item_fails_generate`.

---

### Task 1: Hàm luật chọn loại bài và danh sách bài

**Files:**
- Modify: `app/orchestrator/config.py` (`LevelDefaults`, `LEVEL_DEFAULTS`, `directive_for`, thêm `coding_plan`, `PROJECT_KEYWORDS`)
- Modify: `app/contracts.py` (`HrOverrides` thêm `coding_mode`)
- Modify: `app/orchestrator/fsm.py:125` (truyền `request.position`)
- Test: `test/orchestrator/test_config.py`

**Interfaces:**
- Produces:
  - `PROJECT_KEYWORDS: tuple[str, ...] = ("frontend", "front-end", "full-stack", "fullstack", "react")`
  - `class CodingPlan(BaseModel): mode: CodingMode; problems: list[ProblemSpec]`
  - `coding_plan(level: SeniorityLevel, position: str = "", mode: CodingMode | None = None) -> CodingPlan`
  - `directive_for(level: SeniorityLevel, overrides: HrOverrides | None = None, position: str = "") -> AssignmentDirective`
  - `HrOverrides.coding_mode: CodingMode | None = None`

- [ ] **Step 1: Write the failing tests** trong `test/orchestrator/test_config.py`:

```python
@pytest.mark.parametrize("level,position,mode,diffs,minutes", [
    (L.intern, "Backend Intern", CodingMode.dsa, ["easy", "easy"], [15, 15]),
    (L.junior, "Frontend Developer", CodingMode.dsa, ["easy", "medium"], [15, 15]),  # intern/junior luôn DSA
    (L.mid, "Backend Engineer", CodingMode.dsa, ["medium"], [30]),
    (L.mid, "Senior React Developer", CodingMode.project, ["medium"], [30]),
    (L.senior, "Full-Stack Engineer", CodingMode.project, ["hard"], [30]),
    (L.senior, "Data Engineer", CodingMode.dsa, ["hard"], [30]),
])
def test_coding_plan_by_level_and_position(level, position, mode, diffs, minutes):
    plan = coding_plan(level, position)
    assert plan.mode == mode
    assert [p.difficulty.value for p in plan.problems] == diffs
    assert [p.minutes for p in plan.problems] == minutes

def test_coding_plan_edge_positions():
    assert coding_plan(L.mid, "").mode == CodingMode.dsa
    assert coding_plan(L.mid, "FRONT-END lead").mode == CodingMode.project
    assert coding_plan(L.mid, "Reactive systems").mode == CodingMode.project  # chứa "react": chấp nhận (Claude chọn)

def test_hr_mode_override_wins():
    assert coding_plan(L.mid, "Frontend", CodingMode.dsa).mode == CodingMode.dsa
    assert coding_plan(L.mid, "Backend", CodingMode.project).mode == CodingMode.project

def test_project_override_keeps_directive_valid():
    d = directive_for(L.intern, HrOverrides(coding_mode=CodingMode.project), "Backend Intern")
    assert d.coding_mode == CodingMode.project and d.ai_assistant_enabled
    assert len(d.problems) <= 2

def test_directive_assistant_only_in_project():
    assert not directive_for(L.senior, None, "Backend").ai_assistant_enabled
    assert directive_for(L.senior, None, "Frontend").ai_assistant_enabled

def test_directive_for_default_position_keeps_old_signature():
    assert directive_for(L.junior).problems == coding_plan(L.junior).problems
```

- [ ] **Step 2: Run to verify it fails** — `.venv/bin/python -m pytest test/orchestrator/test_config.py -q` → FAIL (`coding_plan` chưa có).

- [ ] **Step 3: Implement.** `LevelDefaults.coding_mode` bỏ (loại bài giờ do `coding_plan` quyết); `LEVEL_DEFAULTS[mid/senior].problems` giữ nguyên (1 bài 30'). `coding_plan`: intern/junior luôn DSA; mid/senior PROJECT khi `position.lower()` chứa một từ trong `PROJECT_KEYWORDS`; `mode` (HR) thắng mọi thứ. HR ép PROJECT mà cấp có 2 bài → giữ 2 bài (validator cho phép ≤ 2). `directive_for` dùng `coding_plan(level, position, o.coding_mode)` cho `coding_mode` và danh sách bài mặc định; `o.problems` vẫn thắng danh sách bài. `fsm.py:125` truyền `request.position`. Sửa mọi chỗ khác đọc `LevelDefaults.coding_mode` (grep) cho dùng `coding_plan`.

- [ ] **Step 4: Run** test file trên → PASS; Orchestrator suite → 514 + mới, xanh; kịch bản 19 `ĐẠT`.

- [ ] **Step 5: Commit** `feat(orchestrator): luat chon loai bai va so bai theo cap + vi tri (D2)`.

### Task 2: `code_snapshot` nhận `files` (PROJECT)

**Files:**
- Modify: `app/contracts.py` (`CodeSnapshot`)
- Modify: `app/orchestrator/fsm.py` (`_snapshot`)
- Modify: `docs/orchestrator/hop-dong-api.md` (mục 4, dòng `code_snapshot`: bỏ câu "cần phía AI cập nhật trước")
- Test: `test/orchestrator/test_contracts.py`, `test/orchestrator/test_fsm_session.py`

**Interfaces:**
- Produces: `CodeSnapshot.code: str | None = None`, `CodeSnapshot.files: dict[str, str] | None = None` (đúng một trong hai khác `None`); `flatten_files(files: dict[str, str]) -> str` trong `app/contracts.py`.

- [ ] **Step 1: Write the failing tests:**

```python
def test_code_snapshot_needs_exactly_one_of_code_or_files():
    CodeSnapshot(ts=0, code="")            # xoá hết code vẫn hợp lệ
    CodeSnapshot(ts=0, files={"/App.js": "x"})
    with pytest.raises(ValidationError): CodeSnapshot(ts=0)
    with pytest.raises(ValidationError): CodeSnapshot(ts=0, code="a", files={"/A.js": "b"})

def test_flatten_files_is_sorted_and_labelled():
    assert flatten_files({"/b.js": "B", "/a.js": "A"}) == "// file: /a.js\nA\n\n// file: /b.js\nB"

def test_project_snapshot_is_what_gets_submitted():  # test_fsm_session.py, buổi PROJECT
    # vào in_coding, gửi CodeSnapshot(files=...), để hết giờ → ProblemResult.code == flatten_files(files)
```

- [ ] **Step 2: Run** → FAIL.
- [ ] **Step 3: Implement** validator trên `CodeSnapshot`; `flatten_files` đúng định dạng ở test; `_snapshot` lưu `e.code if e.code is not None else flatten_files(e.files)`. Mọi nơi khác vẫn đọc `ctx.latest_code` (chuỗi), không đổi.
- [ ] **Step 4: Run** test + Orchestrator suite + kịch bản → xanh.
- [ ] **Step 5: Commit** `feat(orchestrator): code_snapshot nhan files cho bai PROJECT`.

### Task 3: Hộp thư — hành động từ sự kiện backend giao cho worker

**Files:**
- Modify: `app/orchestrator/sessions.py` (`SessionView.queued`, `BACKEND_EVENTS`, hộp thư trong `SessionStore`)
- Modify: `docs/orchestrator/hop-dong-api.md` (mục 3.2 phản hồi, mục 4 ghi chú: backend nhận `actions: []` và `queued`)
- Test: `test/orchestrator/test_sessions.py`, `test/orchestrator/test_serve.py`

**Interfaces:**
- Produces:
  - `BACKEND_EVENTS = frozenset({"precheck_result", "quiz_answered", "part_submitted", "code_snapshot", "code_run", "signal_received", "hr_decision", "review_submitted"})` trong `sessions.py`
  - `SessionView.queued: int = 0` — số hành động vừa xếp vào hộp thư (chỉ khác 0 trong phản hồi cho sự kiện backend)
  - Hành vi: phản hồi cho sự kiện thuộc `BACKEND_EVENTS` có `actions == []`; hành động của nó (sau `action_filter`) nối vào hộp thư của buổi. Mọi lời gọi `send` khác (worker) trả `hộp thư + hành động mới`, rồi xoá hộp thư. `get` không đụng hộp thư.

- [ ] **Step 1: Write the failing tests** (dùng store test sẵn có với đồng hồ giả):

```python
async def test_backend_event_actions_go_to_outbox(store_in_coding):
    v = await store.send(iid, {"type": "part_submitted"})
    assert v.actions == [] and v.queued >= 1
    w = await store.send(iid, {"type": "tick"})
    assert any("say" in a for a in w.actions)        # câu hỏi về lời giải tới worker

async def test_outbox_drains_once(store_in_coding):
    await store.send(iid, {"type": "part_submitted"})
    first = await store.send(iid, {"type": "tick"})
    second = await store.send(iid, {"type": "tick"})
    assert first.actions and not any(a in second.actions for a in first.actions if "say" in a)

async def test_idle_tick_still_drains_outbox(...):   # tick bị bỏ qua vì rảnh (skip_idle_ticks) vẫn trả hộp thư

async def test_outbox_order_is_queued_then_new(...):  # hộp thư đứng trước hành động của chính lời gọi worker

async def test_outbox_dropped_when_session_ends(...): # buổi vào END_STATES: hộp thư xoá cùng session, không rò bộ nhớ

async def test_get_does_not_drain_outbox(...):

async def test_serve_backend_event_returns_queued(client):  # test_serve.py: POST events code_run → 200, actions [], queued ≥ 0
```

- [ ] **Step 2: Run** → FAIL.
- [ ] **Step 3: Implement.** Hộp thư là `dict[str, list[dict]]` trong bộ nhớ của `SessionStore`, đọc/ghi trong khoá của buổi. Mất khi Orchestrator khởi động lại *(Claude chọn: chấp nhận ở lát này; ghi vào hợp đồng mục 4)*. Đường `tick` rảnh trả `_view(session)` hiện tại: thêm hộp thư vào đó. Xoá hộp thư ở chỗ `_view` bỏ session khi `END_STATES`, **sau khi** đã trả những gì còn trong hộp thư cho lời gọi đó nếu là worker.
- [ ] **Step 4: Run** test + Orchestrator suite + kịch bản → xanh.
- [ ] **Step 5: Commit** `feat(orchestrator): hop thu giao hanh dong tu su kien backend cho worker`.

### Task 4: Hành động giao diện `ui:problem`, `ui:timer_warning` và worker gọi `ui-command`

**Files:**
- Modify: `app/orchestrator/actions.py` (`actions_from_trace` thêm tham số `problem`)
- Modify: `app/orchestrator/sessions.py` (`_view` truyền thông tin bài hiện tại)
- Modify: `app/infra/backend_client.py` (thêm `ui_command`)
- Modify: `app/agents/interview/orchestrator_path.py` (`run` xử lý `"ui"`)
- Modify: `docs/orchestrator/hop-dong-api.md` (mục 5 thêm hàng `{"ui": ...}`; mục 6 ghi "đã có ở phía AI")
- Test: `test/orchestrator/test_actions.py`, `test/orchestrator/test_sessions.py`, `test/interview/unit/test_orchestrator_path.py`

**Interfaces:**
- Consumes: `TimerWarning` effect (`type="timer_warning"`, `phase`), `RequestAgentTurn(trigger="problem_start")` (FSM sẵn có, cũng phát khi vào lại giữa bài).
- Produces:
  - `actions_from_trace(trace: list[dict], problem: dict | None = None) -> list[dict]`; `problem = {"index": int, "total": int, "deadline": float}`
  - Hành động: `{"ui": {"type": "ui:problem", "payload": {"index", "total", "deadline"}}}` đặt **ngay trước** câu nói của lượt `problem_start`; `{"ui": {"type": "ui:timer_warning", "payload": {"phase": str}}}` cho mỗi effect `timer_warning`.
  - `BackendClient.ui_command(interview_id: str, type: str, payload: dict) -> bool | None` — `POST {base}/{id}/ui-command` body `{"type", "payload"}`; `True` thành công, `None` khi `404` (endpoint chưa có), `False` lỗi khác.

- [ ] **Step 1: Write the failing tests:**

```python
def test_problem_start_emits_ui_problem_before_say():
    acts = actions_from_trace([step_with_effects([{"type": "request_agent_turn", "trigger": "problem_start"}],
                                                 agent_text="Bài 1: ...")],
                              problem={"index": 0, "total": 2, "deadline": 1000.0})
    assert acts[0] == {"ui": {"type": "ui:problem", "payload": {"index": 0, "total": 2, "deadline": 1000.0}}}
    assert acts[1] == {"say": "Bài 1: ..."}

def test_timer_warning_emits_ui_timer_warning(): ...
def test_no_problem_info_no_ui_problem(): ...          # problem=None (ngoài in_coding) → không có ui:problem

async def test_view_passes_current_problem(...):        # test_sessions.py: sang bài 2 → payload index 1, total 2, deadline = ctx.deadline

async def test_worker_runs_ui_action(...):              # FakeBackend ghi lại ui_command(id, "ui:problem", payload)
async def test_ui_command_404_disables_ui_for_session(...):  # ui_command trả None → lần sau không gọi nữa, log warning đúng 1 lần
async def test_ui_action_dropped_when_not_speaking(...):     # speak=False → không gọi ui_command (như switch_mode)
```

- [ ] **Step 2: Run** → FAIL.
- [ ] **Step 3: Implement.** `_view` tính `problem` khi `ctx.state == in_coding`: `{"index": ctx.problem_index, "total": len(ctx.directive.problems), "deadline": ctx.deadline}`. Giữ `{"switch_mode": "code"}` như lát 1 *(Ruling: chỉ bỏ khi F1/B4 xong, để màn hình hiện nay vẫn chuyển)*. Worker: thêm `FakeBackend.ui_command` vào test; `OrchestratorDriver` giữ cờ `_ui_off` theo buổi.
- [ ] **Step 4: Run** Orchestrator + worker suite + kịch bản → xanh.
- [ ] **Step 5: Commit** `feat(orchestrator): lenh giao dien ui:problem, ui:timer_warning qua ui-command`.

### Task 5: Keo — loại bài theo đề VoxHire đang hiện

**Files:**
- Modify: `app/orchestrator/adapters/voxhire.py` (`request_from_detail`)
- Test: `test/orchestrator/test_voxhire_glue.py`

**Interfaces:**
- Consumes: `coding_plan` (Task 1), `HrOverrides.coding_mode` (Task 1).
- Produces: `request_from_detail` đặt `overrides.coding_mode` = `mode` của bài đầu trong đề VoxHire (`"project"` / `"dsa"`; lạ → không ghi đè) và phút mỗi bài lấy từ `coding_plan(level, position, mode).problems` tại cùng vị trí (hết thì lấy bài cuối).

- [ ] **Step 1: Write the failing tests:**

```python
def test_voxhire_project_problem_sets_project_mode():
    req = request_from_detail(detail(level="mid", position="Backend", problems=[{"mode": "project", ...}]), L.intern)
    assert req.overrides.coding_mode == CodingMode.project
    assert directive_for(req.level, req.overrides, req.position).ai_assistant_enabled

def test_voxhire_dsa_two_problems_minutes_from_plan(): ...   # junior 2 bài → [15, 15]
def test_unknown_mode_does_not_override(): ...
```

- [ ] **Step 2: Run** → FAIL.
- [ ] **Step 3: Implement** trong khối `# KEO TẠM — xoá khi: B3` sẵn có (K2), không thêm khối mới.
- [ ] **Step 4: Run** Orchestrator suite + kịch bản → xanh.
- [ ] **Step 5: Commit** `fix(orchestrator): keo K2 lay loai bai theo de VoxHire`.

### Task 6: `/generate` trả `problems[]` theo luật

**Files:**
- Modify: `app/schemas/assignment.py` (`AssignmentRequest.difficulty`, `Assignment.problems`)
- Modify: `app/agents/assignment/domain/prompts.py` (`build_user_prompt` thêm dòng `DIFFICULTY (if forced)`)
- Modify: `app/agents/assignment/agent.py` (tách `_generate_one`, `run_assignment_agent` toả N lời gọi)
- Modify: `docs/orchestrator/yeu-cau-phan-lam-bai.md` (mục 5: đánh dấu các dòng phía AI đã xong, kèm commit)
- Test: Create `test/assignment/__init__.py`, `test/assignment/test_multi_problem.py`

**Interfaces:**
- Consumes: `coding_plan` (Task 1); `SeniorityLevel`, `CodingMode` của `app/contracts.py` (ánh xạ sang `app/schemas/assignment.CodingMode` bằng `.value`).
- Produces:
  - `AssignmentRequest.difficulty: str | None = None` (`easy` / `medium` / `hard`)
  - `Assignment.problems: list[CodingChallenge] = []`; khi có bài: `coding == problems[0]`
  - `_generate_one(req: AssignmentRequest) -> Assignment` — đúng thân hàm `run_assignment_agent` hiện nay
  - `run_assignment_agent(req: AssignmentRequest) -> Assignment`

- [ ] **Step 1: Write the failing tests** (monkeypatch `_generate_one`, không gọi LLM):

```python
async def test_junior_backend_gets_two_dsa_items(fake_one):
    a = await run_assignment_agent(req(level="junior", position="Backend Dev", track="tech"))
    assert [p.difficulty for p in a.problems] == ["easy", "medium"]
    assert all(p.mode.value == "dsa" and not p.ai_assistant_enabled for p in a.problems)
    assert a.coding == a.problems[0]
    assert [c.coding_mode for c in fake_one.calls] == ["dsa", "dsa"]          # ép mode + độ khó từng lời gọi
    assert [c.difficulty for c in fake_one.calls] == ["easy", "medium"]

async def test_mid_frontend_gets_one_project(fake_one): ...   # 1 bài, mode project, ai_assistant_enabled True
async def test_hr_coding_mode_is_honoured(fake_one): ...      # req.coding_mode="dsa" cho mid Frontend → dsa
async def test_no_level_keeps_old_behaviour(fake_one): ...    # level None → đúng 1 lời gọi, req không đổi, problems == [coding]
async def test_nontech_keeps_cognitive(fake_one): ...         # track nontech → 1 lời gọi, problems == []
async def test_one_failed_item_fails_generate(fake_one): ...  # 1 trong 2 lời gọi raise → run_assignment_agent raise
async def test_item_mode_mismatch_is_corrected(fake_one): ... # model trả mode/ai_assistant sai → ghi đè theo luật
```

- [ ] **Step 2: Run** `.venv/bin/python -m pytest test/assignment -q` → FAIL.
- [ ] **Step 3: Implement.** Có `level` hợp lệ (có trong `LEVEL_DEFAULTS`) và `track != "nontech"` → `coding_plan(level, position, mode từ req.coding_mode)`; gọi `_generate_one` song song (`asyncio.gather`) mỗi bài một lần với `coding_mode` và `difficulty` ép; mỗi bài lấy `coding`, ghi đè `mode`, `difficulty`, `ai_assistant_enabled` theo luật; ghép `Assignment(type=coding, summary=bài đầu, coding=problems[0], problems=...)`. Một lời gọi trả `type` khác `coding` hoặc thiếu `coding` → lỗi. Ngoài trường hợp đó: một lời gọi như cũ, rồi `problems = [coding]` nếu có. Prompt: thêm `DIFFICULTY (if forced): {req.difficulty or "decide yourself"}` ngay dưới dòng `LEVEL`.
- [ ] **Step 4: Run** test mới + toàn bộ (danh sách đỏ không thêm dòng).
- [ ] **Step 5: Commit** `feat(assignment): /generate tra problems[] theo luat D2`.

---

## Sau plan

- Chưa chạy được đầu–cuối tới khi backend lưu `problems` (B3a: schema `Assignment` của backend hiện bỏ trường lạ) và có `ui-command` (B4). Khi B3 xong: xoá K2.
- Hộp thư trong bộ nhớ mất khi Orchestrator khởi động lại; nếu chạy thật thấy cần, chuyển vào checkpoint (việc riêng).
