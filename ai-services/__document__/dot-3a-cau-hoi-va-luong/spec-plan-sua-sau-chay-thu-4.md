# Đợt 3a-5: sửa sau buổi chạy thật 23a08690 (09/11/2026): spec và plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development. Steps use checkbox (`- [ ]`) syntax.

## Spec

**Vì sao.** Buổi `23a08690` chạy trên HEAD `c3b2071`. Đã kiểm bằng log và checkpoint:

| # | Hiện tượng | Nguyên nhân (đã kiểm bằng code) |
|---|---|---|
| G1 | Câu chính 2 là "vector database (FAISS, Qdrant, Chroma...)". Ứng viên hỏi "Qdrant là gì?", STT ra "Queer Drain là gì?". Agent đáp "Mình ghi nhận rồi, giờ sang câu tiếp nhé." rồi sang câu chính 3. Ứng viên mất câu 2 dù chưa trả lời gì | Model chọn nước `lower` với bản nháp "Vậy bạn đã từng sử dụng công cụ nào để lưu trữ và tìm kiếm dữ liệu dạng vector chưa?". Guard chặn 2 lần vì `llm:F1` (hỏi lặp). `F1_WAIVED_MOVES` (`guard.py`) có nudge, rephrase, redirect, redirect_trick nhưng **không có `lower`**, mà `lower` theo định nghĩa là hỏi lại câu chưa được trả lời bằng cách dễ hơn. Sau đó `_safe` (`interview_core/agent.py`) đi nhánh `qa`, tức `next_main_reply`, và chuyển câu, vì `thin_answer_reply` trả `None` khi ứng viên đang hỏi lại (`_asks_back_free`) |

**Quyết định.**
- G1a: thêm `lower` vào `F1_WAIVED_MOVES`. Lý do giống S5: F1 luôn đúng với nước hỏi lại câu chưa trả lời. Guard vẫn chặn các mã khác (F2..F10) như cũ.
- G1b: safe path ở hỏi đáp, trigger `qa_answer`, khi `_asks_back_free(...)` đúng: **không chuyển câu**. Nói câu cố định `ASK_BACK_FALLBACK`, trong đó có câu chính hiện tại, với `move="ask_back_reask"` và `note=ANSWERS_QUESTION_NOTE`. Câu này tiêu một lượt hỏi lại miễn phí (giới hạn bởi `FREE_ANSWERS_PER_MAIN`), không tính là "cơ hội" D4 (`_is_chance` đã loại note này) và không gọi LLM (Claude chọn).
- Không đổi prompt, guard prompt, D1–D5 hay ngưỡng nào khác.
- Ngoài phạm vi đợt này: G2 (lời nhắc giám sát bỏ lượt đang chờ, `interview/agent.py`) làm sau khi gộp `main`, vì file đó xung đột với `main`.

**Đạt khi.**
- R1: guard trả `ok=False` chỉ với `F1` cho `move="lower"` thì `run_guard` trả `ok=True` và log "guard F1 waived for move lower". `lower` có F1 kèm mã khác thì vẫn bị chặn.
- R2: hỏi đáp, ứng viên hỏi lại (`asks_back` đúng, lượt miễn phí còn), cả hai bản nháp bị chặn: câu nói ra là `ASK_BACK_FALLBACK` có câu chính hiện tại, `main_index` không đổi, `final_source="safe_fallback"`, đúng 1 dòng warning `branch=qa_ask_back`.
- R3: lượt miễn phí đã hết (đã có `FREE_ANSWERS_PER_MAIN` dòng có note) thì safe path chuyển câu như cũ.

## Global Constraints

- Chạy trong `ai-services/`. Baseline HEAD `c3b2071`:
  - `.venv/bin/python -m pytest -q`: **2037 passed**;
  - `.venv/bin/python -m app.orchestrator.run`: **28 ĐẠT**.
- Mọi lần chạy pytest: `(ulimit -v 4000000; timeout 900 .venv/bin/python -m pytest -q ...)`. Máy 15 GB đã OOM khi chạy song song.
- Không sửa BE, FE, `docker-compose*.yml`, `configs/*`, `app/agents/interview/agent.py`, `prompt_files/`. Không commit `.env*`. Chỉ `git add` file của mình. Không push.
- Không ghi vào `evaluation/stt/` hay `__document__/stt-benchmark/`.
- Log chỉ có mã, số đếm và nhánh; không có chữ ứng viên, bản nháp hay câu agent.
- Commit dùng `git -c user.name="<author-name>" -c user.email=<author-email> commit`, kèm trailer `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
- Chú thích ngắn theo giọng của file. Ghi `(Claude chọn)` cạnh giá trị Claude đặt.
- Mỗi thay đổi có test đỏ trước. Không gọi LLM thật trong test.

## Review Focus

1. **Lặp vô hạn**: ứng viên hỏi lại liên tục, guard chặn mãi. Sau `FREE_ANSWERS_PER_MAIN` lần `ask_back_reask`, nhánh này không còn áp dụng nữa và phải chuyển câu (R3).
2. **Câu cuối đã báo** (`ctx.qa_last_question`), **V1** (không có followups) và **không còn câu chính hiện tại** (`p.current_main is None`): nhánh mới không được làm hỏng đường kết thúc hỏi đáp hay nhánh `qa_thin`.
3. **Yêu cầu gợi ý / câu bẫy / hỏi về công ty** (`detect(...)` khác rỗng): `_asks_back_free` đã loại, nên vẫn giữ cách xử lý riêng.
4. **Câu cố định đi qua quota và log**: `ask_back_reask` có `source=fixed`; không làm hỏng `qa_progress`, đếm cơ hội D4 hay `_nudged_since_chance`.
5. **Trigger khác `qa_answer`** (im lặng, coding): giữ hành vi cũ.

---

### Task 1: guard bỏ F1 cho nước `lower`

**Files:**
- Modify: `app/agents/interview_core/guard.py` (`F1_WAIVED_MOVES`, chú thích)
- Test: `test/orchestrator/test_guard.py`

**Interfaces:** không đổi chữ ký. `F1_WAIVED_MOVES` thêm `"lower"`.

- [ ] **Step 1: Viết test đỏ** trong `test_guard.py`, cạnh test miễn F1 hiện có (đang `parametrize` theo `sorted(F1_WAIVED_MOVES)`):
  - `test_f1_is_waived_for_lower`: verdict `ok=False, types=["F1"]`, `move="lower"`, dẫn đến `outcome.ok is True`, `outcome.reasons == []`, caplog có "guard F1 waived for move lower".
  - `test_lower_with_another_type_is_still_blocked`: `types=["F1","F3"]`, `move="lower"`, dẫn đến `ok is False`, `reasons == ["llm:F1","llm:F3"]`.
- [ ] **Step 2: Chạy, thấy đỏ.** `(ulimit -v 4000000; timeout 300 .venv/bin/python -m pytest -q test/orchestrator/test_guard.py)`
- [ ] **Step 3: Sửa** `F1_WAIVED_MOVES = frozenset({"nudge", "rephrase", "redirect", "redirect_trick", "lower"})`. Chú thích: `lower` hỏi lại câu chưa trả lời bằng cách dễ hơn (buổi 23a08690).
- [ ] **Step 4: Chạy file test, rồi cả bộ.**
- [ ] **Step 5: Commit** 2 file: `fix(interview): guard waives F1 for a lower line too (G1a)`.

### Task 2: safe path không chuyển câu khi ứng viên đang hỏi lại

**Files:**
- Modify: `app/agents/interview_core/lines.py` (thêm `ASK_BACK_FALLBACK`, `ask_back_fallback_line(main: str) -> str` theo mẫu `answer_reask_line`)
- Modify: `app/agents/interview_core/agent.py` (`_safe`: nhánh mới `qa_ask_back`, đặt trước nhánh `qa`)
- Modify (nếu cần export): `app/agents/interview_core/policy.py` (hàm công khai `ask_back_free(ctx, trigger) -> bool` gói `_asks_back_free(ctx, qa_progress(ctx), trigger)` và trả False khi `p.current_main is None`, khi V1 không có followups hoặc khi `ctx.qa_last_question`)
- Test: `test/orchestrator/test_live_interview.py` (cạnh `test_qa_safe_fallback_warns_once`)

**Interfaces:**
- Produces: `ASK_BACK_FALLBACK = "Phần này mình chưa giải thích thêm được. Mình nhắc lại câu hỏi nhé: {main} Bạn cứ trả lời theo cách bạn hiểu là được."` (Claude chọn); `ask_back_fallback_line(main) -> str`.
- Reply: `fixed_reply(ask_back_fallback_line(p.current_main.text), "ask_back_reask", note=ANSWERS_QUESTION_NOTE, **fields_giữ_lại)`. Giữ các trường log như nhánh `qa_thin` (prompt_version, model, latency, guard_*, llm_*, draft_text, guard, final_source="safe_fallback"). `move`, `source` và `note` là của câu cố định.

- [ ] **Step 1: Viết test đỏ** (dựng ctx theo test safe-fallback hiện có, câu cuối của ứng viên có dấu hỏi lại, ví dụ "Qdrant là gì?"; guard chặn cả 2 bản nháp):
  - `test_qa_safe_fallback_on_a_question_back_reasks_the_main`: `reply.text == ask_back_fallback_line(Q_hiện_tại)`, `log.main_index` bằng câu hiện tại, `log.move == "ask_back_reask"`, `log.note == ANSWERS_QUESTION_NOTE`, `log.final_source == "safe_fallback"`, đúng 1 warning có `branch=qa_ask_back`, warning không chứa chữ ứng viên.
  - `test_qa_safe_fallback_moves_on_when_free_answers_are_used`: ctx đã có `FREE_ANSWERS_PER_MAIN` dòng note `ANSWERS_QUESTION_NOTE` cho câu hiện tại, dẫn đến hành vi cũ (`BRIDGES[...] + câu kế`).
  - `test_ask_back_reask_is_not_the_chance`: sau một `ask_back_reask`, `_chance_used` / `thin_answer_reply` coi như chưa dùng cơ hội.
  - `test_qa_safe_fallback_on_the_last_question_keeps_old_path`: `ctx.qa_last_question` đúng, dẫn đến hành vi cũ.
- [ ] **Step 2: Chạy, thấy đỏ.** `(ulimit -v 4000000; timeout 300 .venv/bin/python -m pytest -q test/orchestrator/test_live_interview.py -k "safe")`
- [ ] **Step 3: Sửa** `lines.py`, `policy.py` (nếu cần) và `_safe` như Interfaces.
- [ ] **Step 4: Chạy file test, cả bộ, và `app.orchestrator.run`**: 28 ĐẠT.
- [ ] **Step 5: Commit** chỉ các file trên: `fix(interview): a blocked reply to a question back re-asks the main, not moves on (G1b)`.

---

## Sau plan (controller)
- Review từng task (Sonnet cho Task 1, Opus cho Task 2), sau đó review toàn nhánh (Opus). Mỗi lần chỉ chạy một subagent.
- Rebuild `orchestrator`. Báo người dùng.
