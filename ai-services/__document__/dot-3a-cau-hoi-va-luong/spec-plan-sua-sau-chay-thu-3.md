# Đợt 3a-4: sửa sau buổi chạy thật 2faca128 (08/11/2026): spec và plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development. Steps use checkbox (`- [ ]`) syntax.

## Spec

**Vì sao.** Buổi `2faca128` chạy trên code Đợt 3a-3 (HEAD `de587ea`). Hai lỗi mới, đã kiểm bằng log và checkpoint:

| # | Hiện tượng | Nguyên nhân (đã kiểm bằng code) |
|---|---|---|
| F1 | 17:47:23 câu đáp "Trong hệ thống tìm kiếm này, bạn…" bị cắt 0,3 s sau khi phát, không có chữ nào theo sau. 1,5 s sau, lời nhắc giám sát `gaze_away` phát 4,6 s (17:47:24.96 → 17:47:29.57). Câu bị cắt không phát lại; agent im ~14 s đến khi ứng viên tự nói | `_cut_check` (`orchestrator_path.py`) chờ quiet tối đa `CUT_RECOVERY_BUSY_MAX_S`=4 s **tính cả lúc lời nhắc đang phát**, rồi `_replay_cut` thấy `_reminding` còn bật nên bỏ. Không ai lên lịch kiểm lại khi lời nhắc xong |
| F2 | STT bịa lọt bộ lọc: "Các bạn xem phim này." (một FINAL riêng, kết thúc lượt trả lời câu 1 khi quota đã hết, agent chuyển câu dù ứng viên còn nói), "thì xin chào tất cả các bạn" (FINAL đầu lượt), "Hẹn gặp lại các bạn trong những video tiếp theo." (FINAL cuối một lượt thật) | `HALLUCINATIONS` có "hẹn gặp lại các bạn trong video" nhưng không có "trong những video"; không có "xin chào tất cả các bạn" và "xem phim này" |

**Quyết định.**
- D1–D5 giữ nguyên. Lỗi STT nghe sai thuật ngữ ("RAM" thay "RAG") vẫn để plan ASR (hướng A).
- F1: thời gian chờ lời nhắc giám sát **không** tính vào hạn chờ quiet và **không** tính vào TTL của lần phát lại; chỉ giới hạn bởi `_REMINDING_MAX_S` như `_hold_for_reminder`. Lý do: trong lúc nhắc, mic ứng viên bị khoá, nên không có gì "cũ đi" (Claude chọn).
- F1: khi bỏ phát lại, ghi một dòng log INFO có lý do (mã ngắn), không có chữ.
- F2: chỉ thêm cụm; không đổi thuật toán. Câu ngắn dễ gặp trong câu thật thì chỉ vào danh sách khớp cả lượt.

**Đạt khi.**
- R1: câu đáp bị cắt, không có lời thật theo sau, và lời nhắc giám sát phát lâu hơn `CUT_RECOVERY_BUSY_MAX_S`: câu bị cắt phát lại **một lần** sau khi lời nhắc xong.
- R2: lời thật đến trong lúc chờ lời nhắc: không phát lại, lượt thật vẫn gộp như cũ.
- R3: 3 câu bịa của F2 bị lọc; câu thật có chữ tương tự thì không.

## Global Constraints

- Chạy trong `ai-services/`. Baseline trên HEAD `de587ea`:
  - `.venv/bin/python -m pytest -q`: **2011 passed, 4 deselected**;
  - `.venv/bin/python -m app.orchestrator.run`: **28 ĐẠT**.
- Không sửa BE, FE, `docker-compose*.yml`, `configs/*`. Không commit `.env*`. Chỉ `git add` file của mình. Không push.
- Không ghi vào `evaluation/stt/` hay `__document__/stt-benchmark/` (phiên khác sở hữu).
- Log chỉ có độ dài, số đếm, mã lý do; không có chữ ứng viên hay câu agent.
- Commit dùng `git -c user.name="<author-name>" -c user.email=<author-email> commit`, kèm trailer `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
- Chú thích ngắn theo giọng của file. Ghi `(Claude chọn)` cạnh giá trị Claude đặt.
- Mỗi thay đổi có test đỏ trước. Không gọi LLM thật trong test.

## Review Focus

1. **Lời nhắc bắt đầu khi check đang chờ quiet** (T1): cắt → hết grace → ứng viên còn busy → lời nhắc bật giữa chừng → tắt. Vẫn phát lại một lần sau lời nhắc, và hạn 4 s chỉ đếm thời gian busy ngoài lời nhắc.
2. **Lời nhắc kéo quá `_REMINDING_MAX_S`** (T1): không phát lại, không treo task; log lý do.
3. **Phát lại xong lại có lời nhắc khác chen vào giữa câu phát lại** (T1): `_say` R8 đã xử lý; không được phát lại câu bị cắt lần thứ ba.
4. **Phản hồi mới từ server trong lúc chờ lời nhắc** (`_responses` tăng) hoặc buổi kết thúc / ứng viên rời phòng (T1): không phát lại.
5. **Câu thật bị lọc nhầm** (T2): "Dạ xin chào tất cả các bạn, em là Minh, em làm AI engineer", "em hay xem phim này lúc rảnh", "em có làm mấy video tiếp theo về RAG cho team" phải được giữ.

---

### Task 1: phát lại câu bị cắt sau khi lời nhắc giám sát xong

**Files:**
- Modify: `app/agents/interview/orchestrator_path.py` (`_cut_check`, `_replay_cut`)
- Test: `test/interview/unit/test_orchestrator_path.py` (cạnh nhóm R4b, dùng fixture `fast_cut`, `_cut_two_says`, `_settle`)

**Interfaces:**
- Consumes: `self._reminding: asyncio.Event`, `self._user_busy()`, `_REMINDING_MAX_S`, `CUT_RECOVERY_BUSY_MAX_S`, `_CUT_POLL_S`, `CONTINUATION_TTL_S`.
- Produces: `_replay_cut(self, held_s: float = 0.0) -> bool`. `held_s` là số giây check đã chờ lời nhắc; guard TTL thành `self._clock() - self._cut_seen_at - held_s > CONTINUATION_TTL_S`.

- [ ] **Step 1: Viết test đỏ** (tên gợi ý; dùng đồng hồ của rig nếu cần cho TTL):
  - `test_replay_after_a_reminder_longer_than_the_quiet_wait`: cắt, `note_dropped_transcript()`, bật `reminding` trước khi hết grace, giữ lâu hơn `CUT_RECOVERY_BUSY_MAX_S` (đã patch 0.3 → giữ ~0.5 s), tắt → câu bị cắt phát lại đúng một lần (so `rig.said` như `test_cut_by_hallucination_then_quiet_replays_once`).
  - `test_reminder_that_starts_during_the_quiet_wait_does_not_eat_the_wait`: ứng viên busy lúc hết grace, lời nhắc bật giữa lúc chờ rồi tắt, busy hết → phát lại một lần.
  - `test_reminder_time_does_not_count_toward_the_replay_ttl`: thời gian chờ lời nhắc làm tổng thời gian kể từ lúc cắt vượt `CONTINUATION_TTL_S` (patch nhỏ), nhưng phần ngoài lời nhắc thì không → vẫn phát lại.
  - `test_no_replay_when_the_reminder_outlasts_the_cap`: patch `_REMINDING_MAX_S` nhỏ, lời nhắc không tắt → không phát lại, task kết thúc, log có "cut reply not replayed" kèm mã lý do.
  - `test_real_text_during_the_reminder_wait_cancels_the_replay`: trong lúc chờ lời nhắc có lời thật (`_turn_has_text`) → không phát lại.
  - `test_newer_response_during_the_reminder_wait_cancels_the_replay`.
  - `test_no_replay_while_reminding` hiện có vẫn qua (lời nhắc không tắt trong test → không phát lại).
- [ ] **Step 2: Chạy, thấy đỏ.** `.venv/bin/python -m pytest -q test/interview/unit/test_orchestrator_path.py -k "reminder or replay"`
- [ ] **Step 3: Sửa `_cut_check`**: sau grace, vòng poll mỗi `_CUT_POLL_S` khi `_cut_pending() and not _turn_has_text`: lời nhắc đang bật → chờ, cộng dồn `held` (đo bằng `loop.time()`), dừng khi `held >= _REMINDING_MAX_S`; không có lời nhắc mà `_user_busy()` → chờ, chỉ thời gian này tính vào hạn `CUT_RECOVERY_BUSY_MAX_S`; còn lại → thoát. Gọi `_replay_cut(held_s=held)`. Trong guard của `_replay_cut`, mỗi nhánh trả False (trừ khi `_cut_reply` đã None do lần khác xử lý) ghi `logger.info("cut reply not replayed: %s", reason)` với mã như `ttl`, `reminding`, `busy`, `text`, `newer`, `ended`, `away`.
- [ ] **Step 4: Chạy file test, rồi cả bộ.** `.venv/bin/python -m pytest -q` → 2011 + số test mới, không fail.
- [ ] **Step 5: Commit** chỉ 2 file trên: `fix(interview): replay a cut reply after a proctoring reminder (F1)`.

### Task 2: lọc 3 câu bịa mới

**Files:**
- Modify: `app/orchestrator/utterance.py`
- Test: `test/orchestrator/test_utterance.py`

**Interfaces:** không đổi chữ ký. Chỉ thêm mục vào hai tuple.

- [ ] **Step 1: Viết test đỏ**:
  - bị lọc: "Các bạn xem phim này.", "thì xin chào tất cả các bạn", "Xin chào tất cả các bạn", "Hẹn gặp lại các bạn trong những video tiếp theo.", "Hẹn gặp lại trong những video tiếp theo nhé".
  - giữ: "Dạ xin chào tất cả các bạn, em là Minh, em làm AI engineer", "em hay xem phim này lúc rảnh", "em có làm mấy video tiếp theo về RAG cho team", "Xin chào", "Xem phim".
- [ ] **Step 2: Chạy, thấy đỏ.** `.venv/bin/python -m pytest -q test/orchestrator/test_utterance.py`
- [ ] **Step 3: Thêm** vào `HALLUCINATIONS`: `"xin chào tất cả các bạn"`, `"hẹn gặp lại các bạn trong những video"`, `"trong những video tiếp theo"`; vào `WHOLE_TURN_HALLUCINATIONS`: `"xem phim này"` (cặp "các bạn" bị bỏ trước khi so cả lượt, nên mục không chứa "các bạn"). Chú thích nguồn: buổi 2faca128, `(Claude chọn)`.
- [ ] **Step 4: Chạy file test, rồi cả bộ và giả lập kịch bản.** `.venv/bin/python -m pytest -q` và `.venv/bin/python -m app.orchestrator.run` → 28 ĐẠT.
- [ ] **Step 5: Commit** chỉ 2 file trên: `fix(orchestrator): block three more STT hallucinations (F2)`.

---

## Sau plan (controller)
- Review cuối toàn nhánh (Opus). Rebuild `orchestrator`, `interview-agent`, `ai-services`. Báo người dùng chạy lại buổi ngắn: cắt ngang + lời nhắc, câu cuối thật (R5), phần làm bài (hỏi làm rõ đề, F5).
