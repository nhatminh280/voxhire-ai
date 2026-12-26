# G2: lời nhắc giám sát không được bỏ lượt ứng viên đang nói dở (10/11/2026)

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development. Steps use checkbox (`- [ ]`) syntax.

## Spec

**Vì sao.** Buổi `23a08690`:
- 15:30:50.5–56.7: ứng viên nói (VAD 6,15 s). FINAL 50 ký tự đến lúc 15:30:57.42.
- 15:30:58.21: `gaze_away` nên lời nhắc phát. `_act` (`app/agents/interview/agent.py`, `_wire_proctoring`) gọi `_clear_user_audio_turn()`, tức `session.clear_user_turn()`, **trước** khi lượt kịp commit.
- Kết quả: câu 50 ký tự không vào transcript, orchestrator không nhận lượt đó, agent không đáp.

Lỗi có từ first commit 7431e80. Đã ghi parked ở Đợt 3a-4.

**Quyết định.**
- Chỉ trên đường Orchestrator (có `OrchestratorPath`). Ở lần dọn **trước** lời nhắc: nếu lượt hiện tại đang có lời (`_turn_has_text`: đã có FINAL được giữ sau bộ lọc câu bịa) **hoặc** ứng viên đang nói (`_user_busy()`), thì **commit** lượt (`session.commit_user_turn(...)`) thay cho clear. Lượt đi vào `on_user_turn_completed` như thường, và bộ lọc cả lượt vẫn chạy. Câu đáp bị giữ tới khi lời nhắc xong (`_hold_for_reminder`, đã có).
- Không có lời và không ai đang nói: clear như cũ.
- Lần dọn **sau** lời nhắc giữ nguyên (lúc đó mic đã bị khoá, nên chỉ có tiếng vọng hoặc rác).
- Đường cũ (không có Orchestrator): giữ nguyên.
- Thứ tự: commit hoặc clear, rồi `session.interrupt(force=True)` như hiện tại. Không được để interrupt làm mất lượt vừa commit. Implementer phải kiểm điều này trong code LiveKit 1.6.9 (`voice/agent_session.py`, `agent_activity.py`) và ghi kết luận vào report.
- `commit_user_turn` trả future. Không chờ nó chặn lời nhắc. Lỗi của future chỉ ghi log mã ngắn.

**Đạt khi.**
- R1: lời nhắc bắt đầu khi lượt đã có FINAL chưa commit: lượt được commit đúng 1 lần, không clear, và chữ đó tới orchestrator.
- R2: lời nhắc bắt đầu khi ứng viên đang nói (busy, chưa có FINAL): commit (STT flush) thay cho clear.
- R3: không có lời và không bận: clear như cũ, không commit.
- R4: đường cũ: hành vi y như cũ.
- R5: lượt được commit trong lúc nhắc: câu đáp của agent chỉ phát **sau** lời nhắc, đúng 1 lần.

## Global Constraints
- Chạy trong `ai-services/`. Baseline HEAD `b72cc70`: **2189 passed, 4 deselected**; `app.orchestrator.run --all --quiet`: **28 ĐẠT**.
- Mọi pytest: `(ulimit -v 4000000; timeout 1500 .venv/bin/python -m pytest -q ...)`. Mỗi lần chỉ một subagent.
- Không sửa BE, FE, `docker-compose*.yml`, `configs/*`, `prompt_files/`, `.env*`. Chỉ `git add` file của mình. Không push.
- Log chỉ mã và số đếm, không có chữ ứng viên.
- Commit: `git -c user.name="<author-name>" -c user.email=<author-email> commit`, trailer `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
- TDD, không gọi LLM hay LiveKit thật trong test.

## Review Focus
1. Lượt được commit là một mảnh nối của câu trả lời bị cắt (R4 continuation / merge): không được làm hỏng logic gộp.
2. Lời nhắc thứ hai đến khi lượt commit lần đầu vẫn chưa xong (future chưa resolve): không commit 2 lần.
3. Commit trong lúc agent đang nói (ứng viên chen ngang rồi nhìn ra ngoài): sau interrupt(force) vẫn còn lượt.
4. Lời nhắc kết thúc buổi (`ending=True`, vi phạm thứ N): commit hay bỏ? Đề xuất: vẫn commit để transcript đủ, không phát câu đáp (buổi đã kết thúc).
5. Ứng viên đang nói tiếng ồn hoặc câu bịa: lượt commit bị bộ lọc cả lượt bỏ, không có câu đáp lạ.

---

### Task 1: commit lượt đang dở thay vì bỏ khi lời nhắc bắt đầu

**Files:**
- Modify: `app/agents/interview/agent.py` (`_wire_proctoring` thêm tham số `pending_turn: Callable[[], bool] | None = None`; `_act` dùng nó ở lần dọn đầu; nơi gọi `_wire_proctoring` trên đường Orchestrator truyền vào)
- Modify: `app/agents/interview/orchestrator_path.py` (phương thức công khai `has_pending_turn() -> bool` = `self._turn_has_text or self._user_busy()`)
- Test: `test/interview/unit/test_orchestrator_path.py` (cho `has_pending_turn`); test của proctoring wiring trong `test/interview/` (tìm file đang test `_wire_proctoring` / `_act` với fake session)

- [ ] Step 1: test đỏ cho R1–R5 (fake session ghi lại thứ tự `commit_user_turn` / `clear_user_turn` / `interrupt` / `say`).
- [ ] Step 2: chạy, thấy đỏ.
- [ ] Step 3: sửa.
- [ ] Step 4: chạy file test, cả bộ, rồi `app.orchestrator.run --all --quiet`.
- [ ] Step 5: commit `fix(interview): a proctoring reminder commits the candidate's pending turn instead of dropping it (G2)`.

---

## G2-C (10/11): chờ lượt xong rồi mới nhắc

- Vì sao: G2 cắt lời ứng viên để phát lời nhắc rồi mới cứu lượt bằng `commit_user_turn`; năm lần sửa đều lòi thêm một race với cách LiveKit tự kết thúc lượt (nó bỏ qua `on_user_turn_completed` khi đang phát câu không ngắt được). Người dùng chọn phương án C.
- Luật: khi lời nhắc đến hạn mà ứng viên đang có lượt (`pending_turn()` True), chưa mute, chưa pause, chưa nói. Đợi lượt được giao theo đường thường (end of turn của LiveKit, `on_user_turn_completed`, orchestrator), rồi mới phát. Vi phạm vẫn được đếm ngay lúc có tín hiệu (số đợt, `ui:proctor_count`, metadata phòng); chỉ câu nói phải chờ. Lời nhắc kết thúc buổi (lần thứ N) cũng chờ như vậy, trễ thêm tối đa 6 s.
- Giới hạn: `_PROCTOR_DEFER_MAX_S = 6.0` s (Claude chọn, người dùng đồng ý "khoảng 6 giây"), kiểm tra mỗi `_PROCTOR_DEFER_POLL_S = 0.1` s. Hook `pending_turn` lỗi: phát ngay. Hook lỗi giữa lúc chờ: ghi kết quả `hook_error`, phát ngay. Phiên đóng trong lúc chờ: không nói, không mute, nhả đường nhắc, không gọi `end_interview` lần hai (nhánh này return trước `if ending:`). Nếu người đóng là HR `control:end` hoặc một lần kết thúc trước đó thì buổi đã kết thúc. Nếu ứng viên rời hoặc tải lại trong lúc chờ thì phiên đóng chỉ gửi `candidate_left`, buổi KHÔNG kết thúc ở đó: hết cửa sổ vào lại, phiên chuyển sang `awaiting_hr` để HR quyết định (không phải `end_interview`); số đợt đã lưu trong metadata phòng, nên sau khi ứng viên vào lại, tín hiệu mức cao kế tiếp kết thúc buổi (`ProctorEpisodes(start_count=N)`).
- Dự phòng: quá giới hạn thì chạy đúng đường G2 hiện tại (commit + cứu lượt, như ở bd85fa5), không đổi; các test G2 cũ giờ phủ đường dự phòng này.
- Hoàn tác: 28bebb1 (chọn timeout theo `has_speech_beyond_text` trong `_settle_user_turn`) đã bị da13144 revert vì mất đoạn 1 mỗi khi STT chậm hơn ~0,95 s; không đưa lại.
