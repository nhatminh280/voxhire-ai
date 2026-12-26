# Đợt 3a-3: sửa sau buổi chạy thật f2032b32 (07/11/2026): spec và plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development. Steps use checkbox (`- [ ]`) syntax.

## Spec

**Vì sao.** Trong buổi `f2032b32`, ứng viên hỏi lại câu hỏi nhưng vẫn bị chuyển câu và bị trừ điểm. Đây đúng là lỗi Đợt 3a-2 muốn chặn. Ngoài ra, STT bịa câu cắt ngang câu đáp của agent. Chữ dưới đây trích từ transcript buổi đó.

| # | Hiện tượng | Nguyên nhân (đã kiểm bằng code) |
|---|---|---|
| E1 | "Bạn nhắc lại câu hỏi giúp mình" → "Không sao, mình sang câu tiếp theo nhé." | `asks_back` không có cụm "nhắc lại câu hỏi". Câu bị tính là trả lời mỏng (Q2), mà cơ hội đã dùng nên ra `no_answer` |
| E2 | "FATAPI là gì?" → model đáp bằng một `lower`. Rồi "Thế bạn là API" (STT nghe sai "Thế nào là API?") → chuyển câu `no_answer` | `_chance_used` đếm cả câu `lower` có note `answers_candidate_question`, tức câu đáp lại lời hỏi lại, thành cơ hội D4 |
| E3 | "Cảm ơn các bạn đã theo dõi và hẹn gặp lại." (2 lần), "Amen", "và các bài học tiếp theo", "và bài hát" lọt bộ lọc. Chúng cắt câu đáp của agent ("Bạn có thể kể rõ hơn về một", "Bạn có") rồi bị gộp vào câu trả lời | `is_hallucination` chỉ có cụm "cảm ơn các bạn đã theo dõi" (6/9 chữ, dưới ngưỡng 60%) và không có các câu ngắn này |
| E4 | Lọc được câu bịa thì câu đáp bị cắt **mất luôn**. `drop_continuation` xoá trạng thái nối, câu đáp không phát lại, agent im | Hệ quả của E3 khi đã sửa. Lỗi tồn từ trước: "on_drop xoá continuation khi chỉ một mảnh bị bỏ" (ledger Đợt 3a) |

**Quyết định.**
- D1–D5 giữ nguyên. Hỏi lại không bị phạt. Mỗi câu chính có đúng 1 cơ hội nhắc lại.
- Người dùng chọn hướng A (07/11): lỗi STT nghe sai thuật ngữ ("FATAPI") **không** sửa ở đợt này, mà để cho plan ASR (`__document__/asr-sua-loi/plan.md`).
- Không đổi prompt STT. Benchmark 03/11 cho thấy prompt làm v3 tệ đi.

**Đạt khi.**
- R1: các câu hỏi lại ở bảng T1 được nhận ra. Câu trả lời thật dài, có chứa các chữ đó, thì không bị nhận nhầm.
- R2: câu agent đáp lại lời hỏi lại (note `answers_candidate_question`), kể cả khi là `lower`, không làm mất cơ hội D4. Ứng viên hỏi lại rồi trả lời mỏng thì vẫn được nhắc lại câu hỏi một lần.
- R3: 5 câu bịa của E3 bị lọc. Các câu thật có chữ tương tự thì không bị lọc.
- R4: câu đáp bị cắt bởi một lượt mà sau cùng chỉ có câu bịa hoặc rỗng, và ứng viên không nói tiếp, thì được phát lại **một lần**. Có lời thật trong cùng lượt thì vẫn gộp như cũ, không phát lại.

## Global Constraints

- Chạy trong `ai-services/`. Baseline trên HEAD `e75aea3`:
  - `.venv/bin/python -m pytest -q`: **1927 passed, 4 deselected**;
  - `.venv/bin/python -m app.orchestrator.run`: **27 ĐẠT**.
- Không sửa BE, FE, `docker-compose*.yml`, `configs/*`. Không commit `.env*`. Chỉ `git add` file của mình. Không push.
- Log chỉ có độ dài và số đếm, không có chữ ứng viên.
- Commit dùng `git -c user.name="<author-name>" -c user.email=<author-email> commit`, kèm trailer `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
- Chú thích ngắn theo giọng của file. Ghi `(Claude chọn)` cạnh giá trị Claude đặt.
- Mỗi thay đổi có test đỏ trước. Không gọi LLM thật trong test.

## Review Focus

1. **Câu trả lời thật chứa cụm mới** (T1). Ví dụ: "em sẽ nhắc lại câu lệnh build trong Dockerfile để cache layer" (12 chữ, trả lời thật). Đã có giới hạn ≤ 25 chữ, nên chỉ thêm những cụm khó xuất hiện trong câu trả lời. Phải có test cho đúng câu này.
2. **Hỏi lại mãi để kéo giờ** (T1): sau 2 lần hỏi lại miễn phí, lần thứ 3 có note rỗng, nên một `lower` ở lần này **là** cơ hội. Phải có test.
3. **Câu thật bị lọc nhầm** (T2): "Cảm ơn bạn, hẹn gặp lại" ở cuối buổi thì lọc cũng không sao. Nhưng "em hay nghe bài hát khi code" thì không được lọc. Các câu ngắn chỉ bị lọc khi **cả lượt** đúng bằng câu đó.
4. **Phát lại đè lên lời thật** (T3): ứng viên nói "Amen" (bịa) rồi nói tiếp lời thật trong khoảng chờ. Không được phát lại, và lượt thật vẫn gộp.
5. **Phát lại sau khi đã có phản hồi mới** (T3): có phản hồi mới hơn từ server (`_responses` đã tăng), hoặc đang có lời nhắc giám sát, hoặc buổi đã kết thúc hay ứng viên rời phòng, thì không phát lại.

---

### Task 1: nhận ra "nhắc lại câu hỏi"; câu đáp lời hỏi lại không tính là cơ hội D4

**Files:**
- Modify: `app/agents/interview_core/detect.py` (`ASK_BACK`)
- Modify: `app/agents/interview_core/policy.py` (`_chance_used`, `_nudged_since_chance`)
- Test: `test/orchestrator/test_detect.py`, `test/orchestrator/test_interview_policy.py`
- Create: `scenarios/28_hoi_lai_roi_tra_loi_mong.json` (theo mẫu `scenarios/25_*.json`–`27_*.json`)
- Modify: `evaluation/qa_flow/cases.json` (thêm 2 ca, đúng định dạng hiện có)

**Giá trị:**
- `ASK_BACK` thêm, đúng các cụm: `"nhắc lại câu"`, `"nhắc lại giúp"`, `"nhắc lại được không"`, `"lặp lại câu"`, `"đọc lại câu"`, `"hiểu câu hỏi"`, `"rõ câu hỏi"`, `"nghe không rõ"`, `"nghe chưa rõ"`. Comment: `# (Claude chọn) buổi f2032b32: "Bạn nhắc lại câu hỏi giúp mình" bị chuyển câu`.
- `_chance_used(p)` và `_nudged_since_chance(p)`: một dòng chỉ là cơ hội khi `q.move in CHANCE_MOVES and q.note != ANSWERS_QUESTION_NOTE`. Viết một helper `_is_chance(q) -> bool` để hai hàm dùng chung, không lặp điều kiện. Câu `lower` thứ 3 trở đi không có note (vì `answers_question_note` hết quota), nên vẫn là cơ hội như cũ.

- [ ] **Step 1: Viết test hỏng.**
  - `asks_back` là True với: "Bạn nhắc lại câu hỏi giúp mình", "nhắc lại giúp em với", "em chưa hiểu câu hỏi lắm", "mình nghe không rõ, bạn đọc lại câu được không", "bạn lặp lại câu hỏi được không".
  - `asks_back("em sẽ nhắc lại câu lệnh build trong Dockerfile để cache layer cho nhanh hơn khi build lại nhiều lần trong ngày")` là False (trên 25 chữ). Một câu trả lời thật ≤ 25 chữ có "nhắc lại câu" vẫn True: ghi rõ trong test là chấp nhận (Claude chọn).
  - `admits_unknown("em không hiểu câu hỏi")` là False, như hiện tại.
  - Policy, dựng theo các test Q1/Q2/D4 sẵn có trong `test_interview_policy.py`:
    - (a) Câu chính, rồi ứng viên "FATAPI là gì?", rồi dòng log `lower` có note `answers_candidate_question`, rồi ứng viên "Thế bạn là API". Phải ra `answer_reask`, không phải `no_answer`.
    - (b) Tương tự (a) nhưng câu cuối là "Bạn nhắc lại câu hỏi giúp mình": không ra `no_answer`, model được gọi (lượt hỏi lại miễn phí).
    - (c) Đã có 2 dòng `answers_candidate_question`, dòng `lower` thứ 3 không có note, rồi câu trả lời mỏng: ra `no_answer`.
    - (d) `lower` không có note (model tự hạ độ khó), rồi câu trả lời mỏng: vẫn `no_answer`, test cũ giữ nguyên.
- [ ] **Step 2:** chạy hai file test. Các test mới FAIL.
- [ ] **Step 3:** sửa theo mục Giá trị.
- [ ] **Step 4:** thêm kịch bản 28, theo hai lượt thật (a) và (b) của buổi f2032b32. Thêm 2 ca vào `evaluation/qa_flow/cases.json`: một ca "nhắc lại câu hỏi" sau cơ hội, một ca "là gì" rồi trả lời mỏng sau `lower` có note. Nhãn `hold`. Chạy `.venv/bin/python -m pytest -q test/evaluation` (không gọi LLM).
- [ ] **Step 5:** chạy toàn bộ suite và kịch bản: 1927 + số test mới, **28 ĐẠT**.
- [ ] **Step 6:** commit `fix(interview): nhan "nhac lai cau hoi"; cau dap loi hoi lai khong tinh la co hoi D4 (buoi f2032b32)`.

### Task 2: lọc câu bịa có đuôi thêm và câu bịa ngắn

**Files:**
- Modify: `app/orchestrator/utterance.py` (`HALLUCINATIONS`, `is_hallucination`)
- Test: `test/orchestrator/test_utterance.py`

**Interfaces:** `is_hallucination(text: str) -> bool` giữ nguyên chữ ký. Worker gọi nó ở hai chỗ, `stt_node` và `on_user_turn_completed`.

**Giá trị:**
- `HALLUCINATIONS` thêm `"hẹn gặp lại"`. Comment: `# (Claude chọn) "Cảm ơn các bạn đã theo dõi và hẹn gặp lại", buổi f2032b32`.
- Hằng mới `WHOLE_TURN_HALLUCINATIONS: tuple[str, ...] = ("amen", "bài hát", "và bài hát", "các bài học tiếp theo", "và các bài học tiếp theo")`. Chỉ khớp khi **toàn bộ** lượt, sau khi bỏ dấu câu và tiểu từ (`PARTICLES`), đúng bằng một phần tử. Khớp có dấu hay bỏ dấu theo cùng quy tắc với `is_hallucination` hiện tại. Comment kèm lý do: các câu này có thể nằm trong câu thật nên không dùng ngưỡng 60%.

- [ ] **Step 1: Viết test hỏng.**
  - True: "Cảm ơn các bạn đã theo dõi và hẹn gặp lại.", "Amen", "amen.", "và các bài học tiếp theo", "và bài hát", "Bài hát.".
  - False: "em hay nghe bài hát khi code", "amen là gì vậy", "các bài học tiếp theo em sẽ học về Docker", "Sao mà đi bài này nhỉ?".
  - Các test cũ của `is_hallucination` giữ nguyên.
- [ ] **Step 2:** chạy. Các test mới FAIL.
- [ ] **Step 3:** sửa theo mục Giá trị.
- [ ] **Step 4:** chạy toàn bộ suite và kịch bản.
- [ ] **Step 5:** commit `fix(stt): loc cau bia co duoi them va cau bia ngan (buoi f2032b32)`.

### Task 3: phát lại câu đáp bị một lượt toàn câu bịa hoặc rỗng cắt ngang

**Files:**
- Modify: `app/agents/interview/orchestrator_path.py` (`run`, `_say` nhánh cắt có nối, `drop_continuation`, `note_segment_empty`, và hàm mới)
- Modify: `app/agents/interview/agent.py` (dây `on_drop=` ở `OrchestratorVoiceAgent(...)` khoảng dòng 604)
- Test: `test/interview/unit/test_orchestrator_path.py`, cùng `test/interview/integration/test_orchestrator_wiring.py` nếu dây đổi

**Interfaces:**
- Mới: `OrchestratorDriver.note_dropped_transcript() -> None` (đồng bộ). Agent gọi nó khi một FINAL hoặc một lượt bị lọc là câu bịa. Nó thay cho `drop_continuation` ở dây `on_drop`.
- Giữ nguyên `drop_continuation()` cho các chỗ đang gọi khác: rời phòng, vào lại.
- Hằng mới `CUT_RECOVERY_GRACE_S = 1.5` (Claude chọn).

**Hành vi:**
- Khi `run()` bỏ phần còn lại của một reply vì bị cắt có nối (`skip_say`), driver lưu `_cut_reply = (gen, [câu say bị cắt, các câu say còn lại của reply])`. Reply mới, phản hồi mới, `on_dropped`, rejoin hay kết thúc buổi thì xoá `_cut_reply`.
- `note_dropped_transcript()` và `note_segment_empty()` (giữ hành vi hiện có của nó): nếu đang có nối (`_continuation`) và `_cut_reply`, thì hẹn **một** lần kiểm sau `CUT_RECOVERY_GRACE_S`. Đã có lần hẹn đang chờ thì không hẹn thêm. Task giữ tham chiếu, và bị huỷ khi buổi kết thúc.
- Khi tới giờ kiểm, phát lại nếu **mọi** điều kiện đúng:
  - vẫn `_continuation`;
  - `not _turn_has_text` (chưa có chữ thật từ lúc cắt);
  - `not user_busy()`;
  - `gen == self._responses`;
  - `not ended`, `not away`, `not _reminding.is_set()`.

  Phát lại thì: `_continuation = False`, `_close_turn_speech()`, xoá `_cut_reply`, rồi `run([{"say": t} ...], gen=gen, reply=False)`. Phát lại một lần duy nhất. Log `"cut reply replayed after a dropped or empty turn (%d says)"`. Không phát lại thì không làm gì. Lượt thật đến sau vẫn gộp như hiện tại.
- `on_candidate_turn` với chữ rỗng (nhánh đầu) xử lý như một lượt rỗng: nếu đang có nối thì phát lại ngay theo cùng điều kiện (trừ khoảng chờ), không im lặng xoá.
- Ghi chú trong code: cách này cũng sửa lỗi tồn "on_drop xoá continuation khi chỉ một mảnh bị bỏ", vì mảnh bị bỏ không còn xoá nối ngay.

- [ ] **Step 1: Viết test hỏng**, dùng đồng hồ giả và session giả như các test R4 hiện có:
  - `test_cut_by_hallucination_then_quiet_replays_once`: reply 2 câu say. Câu đầu bị cắt (gap 0.2), rồi `note_dropped_transcript()`, chờ hết khoảng chờ, user không bận. Session phát lại đúng 2 câu đó một lần. `_continuation` là False.
  - `test_cut_by_hallucination_then_real_text_merges_no_replay`: cắt, `note_dropped_transcript()`, rồi `note_user_text()` trong khoảng chờ, rồi lượt có chữ. Không phát lại, và lượt gửi với `merge`.
  - `test_no_replay_when_user_busy_at_check`
  - `test_no_replay_after_newer_response` (`_responses` tăng trong khoảng chờ)
  - `test_no_replay_while_reminding`
  - `test_no_replay_after_end_or_drop`
  - `test_empty_turn_after_cut_replays`: `on_candidate_turn("")` khi đang có nối thì phát lại.
  - `test_empty_segment_then_quiet_replays`: `note_segment_empty()` rồi im thì phát lại.
  - Kiểm dây: lọc câu bịa trong `stt_node` gọi `note_dropped_transcript` chứ không gọi `drop_continuation`.
- [ ] **Step 2:** chạy hai file test. Các test mới FAIL.
- [ ] **Step 3:** cài đặt theo mục Hành vi. Sửa comment của `drop_continuation` và `note_segment_empty` cho đúng cách làm mới.
- [ ] **Step 4:** chạy toàn bộ suite và kịch bản.
- [ ] **Step 5:** commit `fix(worker): phat lai cau dap bi luot toan cau bia/rong cat ngang (buoi f2032b32)`.

## Sau plan (controller)
- Chạy lại bộ giả lập `evaluation/qa_flow` (gemma-4-31b, v7) trên HEAD mới, ước tính khoảng 0,03 USD. Ghi vào `ket-qua-gia-lap.md` một mục mới.
- Rebuild `ai-services`, `orchestrator`, `interview-agent`. Báo người dùng chạy lại buổi ngắn: hỏi lại 2 kiểu, câu cuối hai mảnh (R5), F5.
