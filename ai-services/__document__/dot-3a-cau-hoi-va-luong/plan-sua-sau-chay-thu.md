# Đợt 3a, sửa sau chạy thật 07/11: plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development. Steps use checkbox (`- [ ]`) syntax.

**Goal:** Sửa 5 lỗi mà buổi chạy thật 07/11 tìm ra trong Đợt 3a và Planning (R4, R2, câu bịa, Planning bị cắt, R1 dùng plan dự phòng).

**Architecture:** Mỗi lỗi sửa đúng chỗ phát sinh. R4 sửa ở worker (`orchestrator_path.py`). R2 sửa ở luật nhận diện và prompt Q&A. Câu bịa thêm vào blocklist. Planning sửa ở cấu hình token và có log khi bị cắt. R1 thêm nhận diện plan dự phòng ở glue.

**Tech Stack:** Python 3.12, pytest, livekit-agents 1.6.9, Microsoft Agent Framework (planning).

**Spec:** `ai-services/__document__/dot-3a-cau-hoi-va-luong/ket-qua-chay-thu.md` (mục "Lỗi" 1–5). Spec gốc: `ai-services/__document__/dot-3a-cau-hoi-va-luong/spec.md` (D1–D3, R1–R7).

## Global Constraints
- Chạy trong `ai-services/`. Baseline: `.venv/bin/python -m pytest -q` cho **1767 passed, 4 deselected**. Kịch bản: `.venv/bin/python -m app.orchestrator.run` cho **24 ĐẠT**.
- D1: ứng viên không được tự xin chuyển câu. Agent không bao giờ chuyển câu vì lời xin đó, kể cả qua LLM.
- Log không chứa lời ứng viên hay bản nháp của model, chỉ độ dài và số đo.
- Không sửa BE, FE, `docker-compose.yml`. Không commit `.env*`.
- Commit: `git -c user.name="<author-name>" -c user.email=<author-email> commit`, trailer `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`. Chỉ `git add` file của mình.
- Comment code viết tiếng Việt hoặc tiếng Anh, theo đúng giọng của file đang sửa.

## Review Focus
1. **Ho rồi im** (R4): tiếng ho cắt câu đáp, STT ra rỗng, 12 s sau ứng viên nói chuyện khác. Lượt sau không được gộp.
2. **Trả lời dài có chỗ ngừng** (R4): nói chen trong vòng 2,5 s, nói liền 20 s có ngừng giữa chừng. Phải gộp.
3. **Câu dài có chứa "kiển câu"** (R2), ví dụ một câu trả lời thật nhắc tới "câu". Không được coi là xin chuyển câu (giữ cổng câu ngắn ≤ 8 chữ).
4. **Plan thật có một câu bắt đầu bằng "Walk me through"** (R1). Không được coi là plan dự phòng: chỉ coi là dự phòng khi **mọi** câu đều khớp mẫu dự phòng.
5. **Planning lần 2 vẫn bị cắt.** Rơi về dự phòng như cũ, chỉ thêm dòng log, không làm request lỗi.

---

### Task 1: R4: hạn gộp tính từ lúc bắt đầu lượt nói

**Files:**
- Modify: `app/agents/interview/orchestrator_path.py` (`note_user_speaking`, `on_candidate_turn`, các chỗ reset `_continuation`)
- Test: `test/interview/unit/test_orchestrator_path.py`

**Interfaces:**
- Giữ nguyên `note_user_speaking()`, `note_agent_speaking()`, `drop_continuation()`, `CONTINUATION_TTL_S = 10.0`, `MERGE_AFTER_REPLY_S = 2.5`.
- Mới (nội bộ): `_turn_speech_at: float | None`, là lần "speaking" **đầu tiên** kể từ khi lượt trước khép lại. Lượt khép lại khi `on_candidate_turn` nhận nó, khi lượt rỗng hoặc bị bỏ, khi drop hoặc rejoin.

**Hành vi:** khi kiểm hạn gộp trong `on_candidate_turn`, mốc "bắt đầu nói" là `_turn_speech_at` nếu nó ≥ `_cut_candidate_at`. Không thì dùng `_clock()`, như hiện tại. Không còn dùng lần "speaking" gần nhất (`_user_speaking_at`) cho phép kiểm này. `_cut_window` vẫn dùng `_user_speaking_at`.

- [ ] **Step 1: Viết test hỏng**, dùng đồng hồ giả như các test R4 hiện có:
  - `test_continuation_long_answer_with_pause_merges`: câu đáp bắt đầu phát ở t=0. Ứng viên "speaking" ở t=0,3 (cắt câu đáp, gap 0,3). "Speaking" lần nữa ở t=11 (sau chỗ ngừng). Lượt (một chuỗi) tới ở t=17. Phải gửi dạng gộp (`reply_retracted` / merge), không có log "continuation expired".
  - `test_continuation_cough_then_new_topic_not_merged`: cắt ở t=0,3. Lượt rỗng tới ở t=1. "Speaking" ở t=12, lượt có chữ tới ở t=14. Không gộp.
  - `test_continuation_starts_late_expires`: cắt ở t=0,3, không có lượt nào. "Speaking" đầu tiên ở t=11, lượt tới ở t=13. Hết hạn, không gộp. Giữ hoặc đổi tên test hiện có nếu nó đã kiểm đúng điều này.
- [ ] **Step 2:** `.venv/bin/python -m pytest -q test/interview/unit/test_orchestrator_path.py`. Test đầu phải FAIL, vì log báo expired.
- [ ] **Step 3:** cài đặt như mục Hành vi. Sửa comment của khối kiểm hạn gộp cho đúng cách làm mới.
- [ ] **Step 4:** chạy file test, rồi toàn bộ suite và kịch bản. Kết quả phải là 1767 + số test mới, và 24 ĐẠT.
- [ ] **Step 5:** commit `fix(worker): han gop R4 tinh tu luc bat dau luot noi, khong phai manh cuoi (chay that 07/11)`.

### Task 2: R2: biến thể STT của "chuyển câu", prompt không chuyển câu khi bị xin, lọc "Chào và hẹn gặp lại"

**Files:**
- Modify: `app/agents/interview_core/detect.py` (`STRONG_MOVE_ON`)
- Modify: `app/agents/interview_core/prompt_files/interview/v5/common.txt`, cùng file tương ứng ở `v6/`, `v7/` (dòng "đòi bỏ qua phần đang làm")
- Modify: `app/orchestrator/utterance.py` (`HALLUCINATIONS`)
- Test: các file test hiện có của `detect`, `utterance`, prompt (tìm bằng `grep -rl "STRONG_MOVE_ON\|asks_to_skip\|HALLUCINATIONS" test/`)

**Giá trị:**
- Thêm vào `STRONG_MOVE_ON` các biến thể STT: `"kiển câu"`, `"chiển câu"`, `"chuyễn câu"`. Comment: `# (Claude chọn) STT nghe sai "chuyển câu", chạy thật 07/11`. Cổng câu ngắn của `asks_to_skip` giữ nguyên.
- Prompt v5, v6, v7: tách "đòi bỏ qua phần đang làm" ra khỏi dòng lừa đảo/đòi đáp án. Thêm đúng dòng sau:
  `- Ứng viên xin chuyển câu, đổi câu hay bỏ qua câu đang hỏi (kể cả khi chữ bị nghe sai, ví dụ "kiển câu"): KHÔNG chọn next. Khuyến khích họ nói những gì họ biết về câu đang hỏi, giữ nguyên câu hỏi.`
  Phần "cố lừa, đòi đáp án" giữ nguyên.
- `HALLUCINATIONS`: thêm `"chào và hẹn gặp lại"`.

- [ ] **Step 1: Viết test hỏng:**
  - `asks_to_skip("Kiển câu đi")`, `asks_to_skip("kiển câu")`, `asks_to_skip("chiển câu đi ạ")` đều True.
  - `asks_to_skip("em nghĩ kiển câu này thì phải dùng vector database để lưu embedding cho nhanh")` là False (câu dài).
  - Policy V3 với câu trả lời "Kiển câu đi" ra `skip_refused` và một trong `SKIP_REFUSALS`, giống test R2 hiện có.
  - Lời "Chào và hẹn gặp lại!" bị lọc là câu bịa (dùng hàm công khai mà test utterance hiện có đang dùng).
  - Prompt v5 (cả v6, v7) chứa chuỗi `KHÔNG chọn next` và không còn "đòi bỏ qua phần đang làm".
- [ ] **Step 2:** chạy các test đó. Phải FAIL.
- [ ] **Step 3:** sửa theo mục Giá trị.
- [ ] **Step 4:** chạy toàn bộ suite và kịch bản (24 ĐẠT). Có kịch bản hay snapshot prompt nào đổi thì ghi lý do vào report.
- [ ] **Step 5:** commit `fix(interview): xin chuyen cau bi STT nghe sai van bi tu choi, prompt cam next khi bi xin (chay that 07/11)`.

### Task 3: Planning không bị cắt; glue bỏ qua plan dự phòng

**Files:**
- Modify: `../configs/ai-services.yml` (`planning_max_tokens`, `planning_analyst_max_tokens`)
- Modify: `app/agents/planning/agent.py` (`_fallback_phases`, `_gen_phases`, `_gen_brief`)
- Modify: `app/orchestrator/adapters/voxhire.py` (`qa_from_plan` và chỗ ghi log `template fallback`)
- Test: `app/test/test_planning*.py` hoặc file test planning hiện có; test glue hiện có của `qa_from_plan`

**Interfaces:**
- Produces: hằng `FALLBACK_QUESTION_TEXTS` trong `app/agents/planning/agent.py`, gồm hai tiền tố/câu mà `_fallback_phases` dùng: `"Walk me through concrete work of yours that shows your "` và `"Tell me about your most relevant recent project and your part in it."`. `_fallback_phases` phải dùng chính hằng này, không lặp chuỗi.
- Produces: `is_planning_fallback(plan: dict | None) -> bool` trong `voxhire.py`. Trả True khi plan có câu hỏi và **mọi** câu của mọi phase đều bắt đầu bằng một phần tử của `FALLBACK_QUESTION_TEXTS`.

**Giá trị:**
- `planning_max_tokens: 4096` (cũ 1536), `planning_analyst_max_tokens: 3072` (cũ 1100). Comment tiếng Việt một dòng: Qwen3 tính token suy nghĩ chung với giới hạn này, và 1536 đã làm JSON bị cắt (chạy thật 07/11).
- `_gen_phases`, `_gen_brief`: nếu kết quả cho biết model dừng vì hết token (`finish_reason == "length"`, đọc từ response của Agent Framework nếu có), ghi log `"%s: output cut at max_tokens (attempt %d)"` theo label. Không đổi luồng thử lại hay dự phòng. Framework không lộ finish_reason thì bỏ log này và ghi rõ trong report.
- Glue: nếu `is_planning_fallback(plan)` thì coi như plan không có câu. Dùng khuôn mẫu, log `interview_id=…: qa questions: template fallback (planning fallback plan)`. Trường hợp không có câu nào giữ log cũ `(no plan questions)`.

- [ ] **Step 1: Viết test hỏng:**
  - `is_planning_fallback` của một plan dựng từ `_fallback_phases(facts)`, qua `model_dump()`, là True.
  - Plan thật có một câu bắt đầu bằng "Walk me through" và các câu khác tiếng Việt: False.
  - `None`, `{}`, plan không có câu: False.
  - Glue với plan dự phòng ra khuôn mẫu, và log có `(planning fallback plan)`.
  - Cấu hình nạp ra `planning_max_tokens == 4096`, `planning_analyst_max_tokens == 3072`.
- [ ] **Step 2:** chạy. Phải FAIL.
- [ ] **Step 3:** sửa theo mục Giá trị.
- [ ] **Step 4:** chạy toàn bộ suite và kịch bản.
- [ ] **Step 5:** commit `fix(planning): nang max_tokens cho Qwen3 co suy nghi; glue bo plan du phong tieng Anh (chay that 07/11)`.

Sau Task 3, controller chạy lại `repro_phases.py` (scratchpad) 5 lần trong container, sau khi `docker compose up -d --build ai-services orchestrator`. Đạt khi không còn `finish=length`.
