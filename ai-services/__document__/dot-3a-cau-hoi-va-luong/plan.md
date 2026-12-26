# Đợt 3a: câu hỏi lấy từ plan và sửa luồng hỏi đáp — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Câu hỏi hỏi đáp lấy từ plan của team; agent xử lý đúng "chuyển câu" / "em không biết"; gộp mảnh câu kể cả khi agent đã bắt đầu đáp; không cắt câu trả lời cuối; đọc đề không markdown; F5 không xoá số vi phạm.

**Architecture:** Thay đổi nằm ở glue VoxHire (R1), policy của interview core (R2, R3), FSM (R5), câu giới thiệu đề (R6), worker giọng nói (R4, R7). Lõi FSM chỉ thêm một mốc chờ (`qa_end_due`). Không đổi hợp đồng với BE/FE.

**Tech Stack:** Python 3.12, LangGraph FSM, livekit-agents 1.6.9, pytest; kịch bản `app.orchestrator.run`.

**Spec:** `ai-services/__document__/dot-3a-cau-hoi-va-luong/spec.md` (commit 251a447)

## Global Constraints
- Repo ~/Desktop/VoxHire, nhánh `feat/ai-orchestrator`. Không push, merge, checkout, reset, stash; chỉ `git add <file của mình>`.
- Commit: `git -c user.name="<author-name>" -c user.email=<author-email> commit ... -- <files>`, trailer `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
- Không sửa `backend/`, `frontend/`, `docker-compose*.yml`.
- Log không chứa lời ứng viên hay bản nháp của model (chỉ độ dài, nhãn).
- Câu cố định đúng nguyên văn spec:
  - SKIP_REFUSALS = ("Bạn cứ chia sẻ những gì bạn biết về phần này nhé, chưa chắc cũng không sao.", "Mình muốn nghe cách bạn nghĩ về câu này, bạn cứ nói những gì bạn biết nhé.", "Bạn thử trả lời theo hiểu biết của mình nhé, chưa đầy đủ cũng được.")
  - UNKNOWN_ACK = "Không sao, mình sang câu tiếp theo nhé. "
- Test chạy từ `ai-services/`: `.venv/bin/python -m pytest -q`; kịch bản `.venv/bin/python -m app.orchestrator.run --all --quiet`. Baseline trước Task 1: **1566 passed, 4 deselected; 20 ĐẠT**.

## Quyết định của Claude (ghi lại để người dùng kiểm)
- **C1 (R1):** directive không có trường số câu hỏi đáp. Plan cấp tối đa `QA_PLAN_MAX = 10` câu chính. Câu `text` rỗng hoặc trùng thì bỏ, giữ thứ tự intro → qa.
- **C2 (R3, đổi so với spec):** nhãn `admits_unknown` nằm ở question log và báo cáo của Orchestrator (nước đi của câu đáp). Không gửi nhãn qua transcript BE, vì lượt ứng viên đã được ghi trước khi Orchestrator quyết định. Inspector nhận diện bằng **luật trong prompt** đọc thẳng câu chữ của transcript.
- **C3 (R5):** chờ câu trả lời cuối bằng mốc `qa_end_due` trong FSM, chuyển phần ở tick kế tiếp sau mốc đó. Worker không gửi tick khi ứng viên đang nói hoặc vừa ngừng chưa tới 3 s (R7 cũ, `_ORCH_USER_QUIET_S`), nên tick tự chờ ứng viên nói xong. `TimingRules.qa_last_answer_quiet_s = 2.0`. Review cuối (C1): cũng chờ như vậy khi plan hết câu chính còn giờ, tức là câu đáp `end_qa` cho lượt `qa_answer` (`_agent_turn` gọi `_hold_last_answer`). `end_qa` sau khi im lặng hoặc ở lượt mở đầu thì vẫn sang phần làm bài ngay.
- **C4 (R7):** số đợt vi phạm lưu trong **metadata của phòng LiveKit** (khoá `proctor_episodes`), giữ nguyên các khoá backend đã đặt. Phòng tồn tại qua F5, và cả đường Orchestrator lẫn legacy đều dùng được. Cập nhật lỗi thì giữ số trong bộ nhớ như cũ, ghi log, không làm hỏng buổi.
- **C5 (R2, R3):** "ngắn" nghĩa là ≤ 8 chữ, không đếm tiểu từ lịch sự (`POLITE_PARTICLES`). Câu dài hơn là câu trả lời có nội dung.
  - Ghi chú (review cuối M3): câu từ chối `skip_refused` đặt lại `silence_due` như mọi câu của agent. Ý "không đặt lại đồng hồ im lặng của câu" trong spec được làm thành: `skip_refused` là nước đi bên lề (không tính vào `followups_per_main`), chuỗi nhắc khi im lặng của câu chính (nhắc, hỏi lại, chuyển câu) vẫn chạy tiếp từ chỗ đang dở.

## Review Focus
1. "chuyển câu" nằm **trong** câu trả lời thật ("em chuyển câu lệnh SQL sang ORM cho dễ đọc") → không bị từ chối. Test ở Task 3.
2. "không biết" trong câu trả lời có nội dung ("em không biết chính xác con số nhưng hệ thống chịu được khoảng 2000 request") → không bị coi là `admits_unknown`. Test ở Task 3.
3. Ứng viên rớt mạng hoặc vào lại khi đang chờ `qa_end_due` → không mất câu trả lời, không bỏ qua phần làm bài. Test ở Task 4.
4. Metadata phòng không phải JSON, rỗng, hoặc cập nhật bị lỗi → buổi vẫn chạy, số đếm trong bộ nhớ. Test ở Task 6.
5. Plan thiếu `phases`, phase không có `questions`, câu thiếu `competency` → dùng khuôn mẫu cũ hoặc giá trị rỗng, không lỗi. Test ở Task 2.

---

### Task 1: Đọc đề không kèm markdown (R6)

**Files:** Modify `app/agents/interview_core/scripted.py:72-78`; Create `app/agents/interview_core/speech_text.py`; Test `test/orchestrator/test_speech_text.py`

**Interfaces:** Produces `spoken_brief(statement: str, max_words: int = 30) -> str` (bỏ markdown, lấy câu đầu, cắt tối đa `max_words` chữ, thêm "…" nếu bị cắt).

- [ ] **Step 1: Test**
```python
def test_spoken_brief_strips_markdown_and_takes_first_sentence():
    s = "## Tính toán Precision, Recall, F1\n\n**Role context**: Kỹ sư AI cần hiểu rõ.\n\n### Yêu cầu\nViết hàm tính precision."
    out = spoken_brief(s)
    assert "#" not in out and "**" not in out and "Role context" not in out
    assert out.startswith("Tính toán Precision, Recall, F1")
def test_spoken_brief_drops_code_blocks_tables_and_lists(): ...  # ``` khối code, | bảng |, "- mục" không còn
def test_spoken_brief_caps_words(): assert len(spoken_brief("a " * 80).split()) <= 31
def test_problem_intro_reads_title_brief_and_screen_hint():
    # problem_intro_reply: text == f"Bài 1: {title}. {spoken_brief(statement)} Đề chi tiết đã hiện trên màn hình. Bạn có câu hỏi gì về đề không?"
```
- [ ] **Step 2:** chạy, thấy FAIL.
- [ ] **Step 3:** viết `spoken_brief`. Dòng tiêu đề markdown được giữ chữ, bỏ ký hiệu. Bỏ hẳn: dòng nhãn kiểu `**Role context**: …`, khối code, dòng bảng, dòng danh sách. `problem_intro_reply` dùng câu mới.
- [ ] **Step 4:** chạy test này và cả suite. Kịch bản nào đọc lại nguyên câu giới thiệu thì cập nhật kỳ vọng, ghi tên kịch bản vào report.
- [ ] **Step 5:** commit `fix(interview): doc de khong kem markdown, chi tieu de + cau dau (R6)`.

### Task 2: Câu hỏi hỏi đáp lấy từ plan (R1)

**Files:** Modify `app/contracts.py` (`QaQuestion`), `app/orchestrator/adapters/voxhire.py` (`VoxHireAssignment`, `create_from_detail`), `app/agents/interview_core/context.py:~51`; Test `test/orchestrator/test_voxhire_glue.py` (hoặc file test glue đang có), `test/orchestrator/test_interview_context.py`

**Interfaces:**
- `QaQuestion` thêm `competency: str = ""`, `probe: str = ""` (tương thích ngược).
- Produces `qa_from_plan(plan: dict | None) -> list[QaQuestion]` trong `voxhire.py`: phase `intro` rồi `qa`, `skill = competency or "plan"`, `purpose = main`, bỏ câu rỗng hoặc trùng, tối đa `QA_PLAN_MAX = 10`.
- `VoxHireAssignment(base, problems, qa: list[QaQuestion])`: `qa` không rỗng thì thay `contract.qa_questions`; rỗng thì giữ khuôn mẫu và log `qa questions: template fallback (no plan questions)` (đúng một lần mỗi buổi).

- [ ] **Step 1: Test**
  - `test_qa_from_plan_orders_intro_then_qa_and_keeps_probe`: plan có 2 câu intro + 3 câu qa (dùng đúng cấu trúc plan 05/11: các phase có `id`, `kind`, `questions[{id, text, probe, competency}]`) → ra 5 câu đúng thứ tự, `probe` và `competency` giữ nguyên.
  - `test_qa_from_plan_skips_coding_wrapup_empty_and_duplicates`.
  - `test_qa_from_plan_caps_at_ten`.
  - `test_qa_from_plan_tolerates_bad_plan` (None, thiếu `phases`, phase không có `questions`, câu thiếu `competency`) → `[]` hoặc câu có `skill="plan"`.
  - `test_glue_session_uses_plan_questions`: `create_from_detail` với detail có plan → câu chính đầu tiên agent hỏi là câu intro-1 của plan.
  - `test_glue_falls_back_to_templates_without_plan_questions`.
  - `test_context_shows_probe_for_current_main`: câu chính hiện tại có `probe` thì ngữ cảnh gửi LLM có dòng `Hướng hỏi tiếp gợi ý: <probe>`. `probe` rỗng thì không có dòng đó.
- [ ] **Step 2:** FAIL. **Step 3:** cài đặt. **Step 4:** suite + kịch bản (kịch bản dùng mock_ports không bị ảnh hưởng). **Step 5:** commit `feat(orchestrator): cau hoi hoi dap lay tu plan cua team, kem probe (R1)`.

### Task 3: "Chuyển câu" bị từ chối, "em không biết" sang câu kế (R2, R3)

**Files:** Modify `app/agents/interview_core/detect.py`, `lines.py`, `policy.py` (`_qa`), `app/contracts.py` (`QA_SIDE_MOVES`), `app/agents/inspector/domain/prompts.py`; nước đi mới phải được nhận ở `moves.py` hoặc ở nơi kiểm tra nước đi hợp lệ, nếu có; Test `test/orchestrator/test_interview_policy.py`, `test/orchestrator/test_detect.py`; kịch bản mới `scenarios/21_xin_chuyen_cau_bi_tu_choi.json`, `scenarios/22_em_khong_biet.json`

**Interfaces:**
- `detect.py`:
  - `asks_to_skip(text: str) -> bool`: có `STRONG_MOVE_ON`, không có `NEGATED_MOVE_ON`, và ≤ `SHORT_MAX_WORDS = 8` chữ (không đếm `POLITE_PARTICLES`).
  - `admits_unknown(text: str) -> bool`: có cụm trong `UNKNOWN = ("không biết", "chưa biết", "không rõ", "chưa rõ phần này", "chưa tìm hiểu", "chưa làm cái này", "chưa làm phần này", "chưa dùng bao giờ", "chưa từng làm", "không nhớ")`, cũng ≤ 8 chữ.
- `lines.py`: `SKIP_REFUSALS`, `UNKNOWN_ACK` (nguyên văn ở Global Constraints).
- `policy._qa`, chỉ áp dụng cho variant có follow-up (V2/V3). Thứ tự kiểm tra:
  1. `is_unclear` (giữ nguyên).
  2. `qa_last_asked` + silence (giữ nguyên).
  3. Đã hết follow-up (giữ nguyên).
  4. Nhánh mới: nếu `last_move != "move_on_check"`:
     - `admits_unknown(last_said)` → `Scripted(next_main_reply(ctx, bridge=UNKNOWN_ACK))`, log `move="admits_unknown"`. Câu cuối thì `LAST` vẫn thắng như hiện tại.
     - Không thì, nếu `asks_to_skip(last_said)` → `Scripted(fixed_reply(SKIP_REFUSALS[k % 3], "skip_refused"))`, với `k` là số lần `skip_refused` đã có trong phần hỏi đáp.
  5. Phần còn lại giữ nguyên. Nhánh `move_on_check` (D2) không đổi.
- `QA_SIDE_MOVES` thêm `"skip_refused"`, nên nước này không tính vào follow-up và lần hỏi lại sau khi vào lại phòng bỏ qua nó.
- Inspector prompt thêm một đoạn: một câu trả lời kiểu "em không biết / chưa tìm hiểu / chưa làm" cho một câu hỏi là **tín hiệu trừ điểm** cho năng lực của câu đó (ứng viên chưa tìm hiểu). Ghi vào phần điểm yếu, không tự động loại.

- [ ] **Step 1: Test**
  - `test_asks_to_skip_short_only`: "chuyển câu đi" → True; "Mình chuyển câu khác nhé ạ" → True; "em chuyển câu lệnh SQL sang ORM cho dễ đọc hơn" → False; "khoan chuyển, cho em nghĩ" → False.
  - `test_admits_unknown_short_only`: "em không biết ạ" → True; "phần này em chưa tìm hiểu" → True; "em không biết chính xác con số nhưng hệ thống chịu được khoảng 2000 request" → False.
  - `test_skip_request_is_refused_and_keeps_main` (V3): sau câu chính 0, ứng viên "chuyển câu đi" → `Scripted`, text ∈ `SKIP_REFUSALS`, `move == "skip_refused"`, `main_index is None`; lần sau dùng biến thể khác.
  - `test_skip_refused_does_not_use_followup_slot`.
  - `test_skip_after_move_on_check_still_moves_on` (D2 giữ nguyên).
  - `test_admits_unknown_moves_to_next_main_with_ack`: text bắt đầu bằng `UNKNOWN_ACK`, `main_index == 1`, `move == "admits_unknown"`.
  - `test_admits_unknown_on_last_question_ends_qa_like_today`.
  - `test_skip_request_never_reaches_llm`: không bao giờ trả `Generate`.
  - `test_inspector_prompt_mentions_admits_unknown`: prompt có câu chữ về "không biết" là tín hiệu trừ điểm.
- [ ] **Step 2:** FAIL. **Step 3:** cài đặt và viết 2 kịch bản mới (bám mẫu `18_tat_micro_noi_vun.json`). **Step 4:** suite + kịch bản (22 ĐẠT). Kịch bản cũ nào mâu thuẫn với D1 thì sửa, ghi lý do vào report. **Step 5:** commit `fix(interview): tu choi xin chuyen cau, "khong biet" sang cau ke va tru diem (R2, R3)`.

### Task 4: Không cắt câu trả lời cuối của phần hỏi đáp (R5)

**Files:** Modify `app/orchestrator/config.py` (`TimingRules`), `app/contracts.py` (`InterviewContext.qa_end_due: float | None = None`), `app/orchestrator/fsm.py` (`_react_to_speech`, xử lý tick, `_enter_coding`, các nhánh rời phòng / vào lại), `app/orchestrator/sessions.py` (`next_due`); Test `test/orchestrator/test_fsm_last_answer.py`; kịch bản mới `scenarios/23_cau_tra_loi_cuoi_hai_manh.json`

**Interfaces:**
- `TimingRules.qa_last_answer_quiet_s: float = 2.0`.
- Khi `in_qa` và (`qa_time_up` hoặc `qa_last_asked` mà câu không phải tiếng đệm): không vào phần làm bài ngay. Đặt `qa_end_due = max(qa_end_due or 0, e.ts + qa_last_answer_quiet_s)`, giới hạn trên là `first_last_answer_ts + qa_answer_grace_s` (với `qa_time_up` thì dùng `deadline` sẵn có). Trả `[]` (không yêu cầu agent nói).
- Mỗi `candidate_spoke` tiếp theo trong lúc chờ được nối vào transcript và đẩy `qa_end_due` lùi lại, có giới hạn trên.
- Tick có `now >= qa_end_due` → `_enter_coding` như cũ. `next_due` có tính `qa_end_due`, để tick không bị bỏ qua vì "không có việc".
- Khi đang chờ: đồng hồ im lặng không chạy (`silence_due = None`), không nhắc.
- `candidate_left` khi đang chờ: giữ `qa_end_due`. Khi `candidate_rejoined`: nếu đã quá mốc thì vào phần làm bài ở tick kế; chưa quá thì tiếp tục chờ. Không hỏi lại câu cuối.

- [ ] **Step 1: Test**
  - `test_last_answer_waits_for_quiet_tick`: câu chính cuối đã hỏi; `candidate_spoke` lúc t → state vẫn `in_qa`; tick t+1,9 → vẫn `in_qa`; tick t+2,0 → `in_coding`.
  - `test_second_fragment_extends_wait`: fragment 2 lúc t+1,5 → tick t+2,0 vẫn `in_qa`; tick t+3,5 → `in_coding`; transcript có cả 2 lượt.
  - `test_wait_capped_by_grace`.
  - `test_time_up_answer_also_waits`.
  - `test_filler_on_last_question_does_not_start_wait`.
  - `test_next_due_includes_qa_end_due`.
  - `test_leave_and_rejoin_during_wait_keeps_answer_and_reaches_coding`.
- [ ] **Step 2:** FAIL. **Step 3:** cài đặt. **Step 4:** suite + kịch bản. Các kịch bản có câu trả lời cuối nay sang phần làm bài ở tick sau, nên cập nhật trace kỳ vọng và liệt kê trong report. **Step 5:** commit `fix(orchestrator): cho cau tra loi cuoi noi xong roi moi sang lam bai (R5)`.

### Task 5: Gộp mảnh câu cả khi agent đã bắt đầu đáp (R4)

**Files:** Modify `app/agents/interview/orchestrator_path.py` (`on_candidate_turn`, `_say`, `run`, `_handle`); Test `test/interview/unit/test_orchestrator_path.py`

**Interfaces:**
- Hằng `MERGE_AFTER_REPLY_S = 2.5` (Claude chọn).
- Một `say` thuộc phản hồi cho lượt ứng viên gần nhất ghi lại `started_at = clock()` lúc gọi `session.say`.
  - Bị ứng viên cắt (`handle.interrupted`, không phải lời nhắc giám sát) trong vòng `MERGE_AFTER_REPLY_S` kể từ `started_at` → đặt `self._continuation = True`.
  - Những `say` còn lại của cùng phản hồi đó thì bỏ, như cơ chế `gen` hiện có.
- `on_candidate_turn`: nếu `self._continuation` → gửi `{"type": "candidate_spoke", "text": text, "merge": True}` (FSM đã gộp và rút câu agent qua `_merge_into_last`), đặt lại `_continuation = False`, log `candidate turn merged after reply started (x.x s)`.
- `say` đến từ tick (nhắc im lặng) hoặc từ lời nhắc giám sát **không** bật `_continuation`.
- Gộp không được (FSM không merge vì có thứ khác chen giữa, `retracted == 0`) thì xử lý như một lượt mới, không lỗi.

- [ ] **Step 1: Test** (fake session và fake clock như các test S4 hiện có)
  - `test_cut_within_window_merges_next_turn`: phản hồi cho lượt A bắt đầu đọc ở t, bị cắt ở t+1,2 → lượt B gửi với `merge: True`; transcript server có một lượt ứng viên "A B".
  - `test_cut_after_window_is_a_new_turn` (t+3,0 → không có `merge`).
  - `test_tick_nudge_cut_does_not_merge`.
  - `test_proctor_cut_does_not_merge`.
  - `test_rest_of_response_dropped_after_continuation`.
  - `test_log_has_no_candidate_text`.
- [ ] **Step 2:** FAIL. **Step 3:** cài đặt. **Step 4:** suite. **Step 5:** commit `fix(interview): goi manh cau khi agent vua bat dau dap trong 2.5 s (R4, I2)`.

### Task 6: F5 không xoá số vi phạm (R7)

**Files:** Modify `app/agents/interview/proctor_policy.py` (`ProctorEpisodes.__init__(..., start_count: int = 0)`), `app/agents/interview/agent.py` (`_wire_proctoring`, nơi tạo `ProctorEpisodes`, bộ đếm `total_violations` của đường legacy); Create `app/agents/interview/room_counter.py`; Test `test/interview/unit/test_room_counter.py`, `test/interview/unit/test_proctor_policy.py`

**Interfaces:**
- `room_counter.py`:
  - `read_count(metadata: str | None, key: str = "proctor_episodes") -> int`: JSON lỗi hoặc thiếu khoá → 0.
  - `merged_metadata(metadata: str | None, count: int, key: str = "proctor_episodes") -> str`: giữ nguyên mọi khoá khác. Metadata không phải JSON object → `{key: count}`, log cảnh báo.
  - `async persist_count(api, room_name: str, metadata: str | None, count: int) -> None`: gọi `api.room.update_room_metadata(...)`. Mọi lỗi chỉ ghi log, không raise.
- Khi worker vào phòng: `start = read_count(ctx.room.metadata)`. Đường Orchestrator: `ProctorEpisodes(..., start_count=start)`. Đường legacy: `total_violations = start`.
- Mỗi khi số đếm tăng → `persist_count(...)` chạy nền (giữ strong ref như mẫu `bg`).
- `start_count >= end_after` (vào lại sau khi đã đủ số vi phạm) → tín hiệu đầu tiên kết thúc buổi như luật hiện tại.

- [ ] **Step 1: Test**
  - `test_read_count_tolerates_bad_metadata` (None, "", "not json", "[]", `{"proctor_episodes": "x"}`).
  - `test_merged_metadata_keeps_backend_keys`.
  - `test_persist_count_swallows_errors`.
  - `test_episodes_start_from_saved_count`: start_count=3, end_after=5 → đợt mới thứ nhất ra count 4, đợt kế ra count 5 và `ending=True`.
  - `test_worker_seeds_count_from_room_metadata` (fake room/api, cả hai đường).
- [ ] **Step 2:** FAIL. **Step 3:** cài đặt; kiểm chữ ký `update_room_metadata` trong livekit-api đang cài. **Step 4:** suite. **Step 5:** commit `fix(proctoring): so vi pham luu trong metadata phong, F5 khong xoa (R7)`.

### Task 7: Kịch bản chạy thật và tài liệu

**Files:** Modify `.superpowers/test-dot-2/03-kich-ban.md` (không commit, nằm trong .superpowers); Create `ai-services/__document__/dot-3a-cau-hoi-va-luong/chay-thu.md`

- [ ] Kịch bản: đổi bước A8 (D1: xin chuyển câu bị từ chối). Thêm các bước:
  - "em không biết" → sang câu kế;
  - câu trả lời cuối có hai mảnh, không bị cắt;
  - đọc đề không markdown;
  - F5 giữa lúc có vi phạm, số đếm cộng dồn (nhìn log `proctoring episode N`);
  - câu hỏi khớp các câu trong plan (xem trang duyệt plan của HR).
- [ ] `chay-thu.md`: bảng nghiệm thu R1–R7, để trống cột kết quả. Commit file này, message `docs(dot-3a): checklist chay thu that`.

---

## Sau plan
- Chỉnh `MERGE_AFTER_REPLY_S` và `qa_last_answer_quiet_s` theo log của buổi chạy thật.
- Chuyển số đếm vi phạm sang Orchestrator (phương án ưu tiên của spec) trước khi lên prod. Số trong metadata phòng LiveKit chỉ sống bằng phòng: ứng viên rời lâu hơn `departure_timeout` (mặc định 20 s) thì phòng đóng và số đếm về 0.
- Nếu Inspector cần nhãn có cấu trúc thay vì luật trong prompt: thêm trường `kind` cho lượt ứng viên ở BE (yêu cầu cho team).
