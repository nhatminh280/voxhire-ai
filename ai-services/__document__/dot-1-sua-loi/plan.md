# Đợt 1 sửa lỗi agent phỏng vấn: Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Sửa tại gốc R1, R2, R3, R5, R6, R7, R8 (buổi chạy thật 02/11/2026) phía `ai-services/`, kèm tài liệu yêu cầu cho team BE; R4 để sang đợt prompt v8.

**Architecture:** Cổng đầu vào nằm ở worker đường orchestrator (VAD 0,4 s + blocklist ở `stt_node` và trước `on_turn`), cộng một hàm thuần `is_unclear` mà FSM và policy cùng dùng. Các luật lượt nói mới (câu an toàn, hỏi chuyển câu, kiểm tra micro, nghe chưa rõ) là câu cố định trong `interview_core` (không LLM, không sửa prompt). FSM sửa con trỏ vào lại theo `move`, ghi câu hỏi lại thành lượt thật, dừng đồng hồ hỏi đáp khi vắng, và nhận sự kiện tuỳ chọn `agent_spoke` để tính im lặng từ lúc phát xong. Assignment nhận `language` (không có thì suy từ JD).

**Tech Stack:** Python 3.12, pydantic v2, FastAPI, LangGraph (sẵn có), livekit-agents 1.6.9 + silero (sẵn có), pytest (`asyncio_mode=auto`).

**Spec:** `ai-services/__document__/dot-1-sua-loi/spec.md`. Hợp đồng: `docs/orchestrator/hop-dong-api.md`. Bằng chứng (gitignore, không commit): `.superpowers/debug-2026-11-03/` (`tong-hop-nguyen-nhan.md`, `c1-b1.md`, `b2.md`, `b4-b7.md`, `a1-stt-input.md`, `repro/`, `b2-evidence/`).

## Global Constraints

- Nhánh `feat/ai-orchestrator`; không push.
- **Chỉ sửa `ai-services/` và `docs/orchestrator/`.** Không sửa `backend/`, `frontend/`, `docker-compose*.yml`, `configs/*.yml`, hạ tầng. Thay đổi BE chỉ nằm trong tài liệu yêu cầu `docs/orchestrator/yeu-cau-ngon-ngu-de-bai.md` (Task 7).
- **Cổng lọc chỉ cho đường orchestrator.** Không sửa `app/infra/stt/__init__.py` (`build_stt`), `AgentSession` legacy ở `app/agents/interview/agent.py:101-108`, `_wire_proctoring`, `_build_turn_handling`. Setting mới chỉ có mặc định Python trong `app/config.py` (env ghi đè), không thêm vào `configs/ai-services.yml`.
- **R4 ngoài phạm vi:** không sửa `app/agents/interview_core/prompt_files/`, `guard.py`, `guard_rules.py`, `moves.py`, `context.py`.
- Biến thể V1 (mốc so sánh) giữ hành vi cũ ở các luật mới, trừ luật "nghe chưa rõ" *(Claude chọn: đó là vệ sinh đầu vào, áp mọi biến thể)*.
- Mỗi lỗi có test đỏ trước. Test ghim và repro trong `.superpowers/debug-2026-11-03/` được chuyển (port) vào bộ test thật như ghi ở từng task; không import gì từ `.superpowers/` hay scratchpad. Không đưa âm thanh hay transcript ứng viên vào repo (trích ngắn trong test là được).
- Không gọi LLM/STT thật trong test (dùng `Fake`/`make_live` của `test/orchestrator/test_live_interview.py`, `FakeClient`/`FakeSession` của `test/interview/unit/test_orchestrator_path.py`).
- Test đang **ghim chính lỗi** chỉ được sửa ở đúng chỗ plan chỉ ra; mọi test khác giữ nguyên.
- Khoá API chỉ ở `.env`; không vào log, test, commit. Log cảnh báo mới không chứa lời ứng viên.
- Chú thích ngắn như code xung quanh; `(Claude chọn)` cạnh lựa chọn của Claude.
- Đường dẫn trong mục **Files** tính từ `ai-services/`, trừ `docs/...` tính từ gốc repo; lệnh `git add` ở bước commit dùng đường dẫn từ gốc repo.
- Lệnh test chạy từ `ai-services/` (baseline đo trên HEAD `cd2ac39`):
  - Orchestrator: `.venv/bin/python -m pytest test/orchestrator -q` → **608 passed, 4 deselected**.
  - Worker: `.venv/bin/python -m pytest test/interview -q` → **182 passed**.
  - Assignment: `.venv/bin/python -m pytest test/assignment -q` → **23 passed**.
  - Toàn bộ: `.venv/bin/python -m pytest -q` → **962 passed, 4 deselected**, không dòng đỏ nào; sau mỗi task vẫn 0 đỏ.
  - Kịch bản: `.venv/bin/python -m app.orchestrator.run --all --quiet` → **19 dòng `ĐẠT`**.
- Commit từ gốc repo, mỗi task một commit:
  `git -c user.name="<author-name>" -c user.email=<author-email> commit -m "<tiêu đề>" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"`.

## Review Focus

1. Câu trả lời thật rất ngắn ("Có", "Dạ", "Không", "Python", "Đâu") không bị coi là tiếng đệm. Test: Task 1 `test_short_real_answers_are_not_unclear`.
2. Lời thật có chữ "cảm ơn" ("Em cảm ơn anh", "cảm ơn bạn đã hỏi") không bị blocklist chặn; một turn ghép (cụm bịa + lời thật) chỉ mất phần bịa ở `stt_node`. Test: Task 1 `test_real_thanks_pass_blocklist`, `test_stt_node_drops_only_the_hallucinated_final`.
3. Ứng viên đáp mơ hồ sau câu hỏi chuyển câu ("vâng", "dạ", "ừ được") thì được coi là câu trả lời, không nhảy câu. Test: Task 4 `test_ambiguous_reply_to_check_is_an_answer`.
4. Rớt mạng nhiều lần liên tiếp, kể cả trong thời gian ân hạn hỏi đáp: câu đang mở giữ nguyên, hạn hỏi đáp cộng dồn đúng mỗi lần vắng. Test: Task 5 `test_three_rejoins_keep_open_main`, `test_pause_adds_each_absence`.
5. Lời nhắc giám sát cắt cả câu đang phát lại, hoặc buổi kết thúc ngay sau khi bị cắt: phát lại tối đa một lần, không phát sau khi kết thúc. Test: Task 6 `test_cut_say_replayed_at_most_once`, `test_no_replay_after_end`.

---

### Task 1: Cổng đầu vào phía worker (R1)

**Files:**
- Create: `app/orchestrator/utterance.py`
- Modify: `app/config.py` (khối ORCHESTRATOR, sau `orchestrator_fallback_legacy`)
- Modify: `app/agents/interview/agent.py` (`OrchestratorVoiceAgent` dòng 164-175, `_build_orchestrator_session` dòng 178-185 — chỉ hai chỗ này)
- Test: Create `test/orchestrator/test_utterance.py`; Modify `test/interview/integration/test_orchestrator_wiring.py` (stub VAD dòng 259)

**Interfaces:**
- Produces:
  - `HALLUCINATIONS: tuple[str, ...]` = `("hãy subscribe cho kênh", "đăng ký kênh", "like và subscribe", "ghiền mì gõ", "để không bỏ lỡ những video", "cảm ơn các bạn đã theo dõi", "cảm ơn các bạn đã xem", "hẹn gặp lại các bạn trong video")` *(Claude chọn: 5 cụm của benchmark STT + họ subscribe/theo dõi; chỉ cụm nhiều chữ)*
  - `is_hallucination(text: str) -> bool` — `contains_phrase(text, HALLUCINATIONS)` của `app/agents/interview_core/text.py`.
  - `FILLERS: frozenset[str]` = `{"à", "á", "ạ", "ơ", "ờ", "ờm", "ừ", "ừm", "hừm", "hm", "hmm", "um", "uhm", "uh", "ah", "eh", "k"}` *(Claude chọn)*
  - `is_unclear(text: str) -> bool` — NFC, chữ thường, bỏ dấu câu, tách theo khoảng trắng; True khi không còn từ nào hoặc mọi từ thuộc `FILLERS`.
  - `Settings.orchestrator_vad_min_speech_s: float = 0.4` (env `ORCHESTRATOR_VAD_MIN_SPEECH_S`).
  - `OrchestratorVoiceAgent.stt_node(self, audio, model_settings)` — async generator bọc `Agent.default.stt_node(self, audio, model_settings)`, bỏ `SpeechEvent` loại `FINAL_TRANSCRIPT` (hoặc `str`) có `is_hallucination(text)`; log INFO một dòng không kèm nội dung.
  - `OrchestratorVoiceAgent.on_user_turn_completed`: turn có `is_hallucination(text)` thì không gọi `on_turn` (lớp C, trước `record` và driver).

- [ ] **Step 1: Write the failing tests** — `test/orchestrator/test_utterance.py` (port `repro/test_a1_downstream.py`, đảo kết luận):

```python
@pytest.mark.parametrize("t", [" Hãy subscribe cho kênh Ghiền Mì Gõ Để không bỏ lỡ những video hấp dẫn",
                               " Cảm ơn các bạn đã theo dõi.", "Hãy like và subscribe nhé",
                               "cam on cac ban da theo doi"])
def test_known_hallucinations_are_caught(t):
    assert is_hallucination(t)

def test_real_thanks_pass_blocklist():
    for t in ("Em cảm ơn anh", "cảm ơn bạn đã hỏi", "Cảm ơn", "Bạn có thể lặp lại câu hỏi cho tôi", ""):
        assert not is_hallucination(t), t

@pytest.mark.parametrize("t", ["", "...", "ừm", "Ờ ờ", " K", "à, ừm."])
def test_fillers_are_unclear(t):
    assert is_unclear(t)

def test_short_real_answers_are_not_unclear():
    for t in ("Có", "Dạ", "Không", "Python", "Đâu", "Khám.", "Dạ không ạ"):
        assert not is_unclear(t), t
```

Trong `test_orchestrator_wiring.py`: sửa stub dòng 259 thành nhận `**kw` và ghi lại; thêm:

```python
def test_orchestrator_session_vad_drops_short_blips(monkeypatch):  # cùng khung test_orchestrator_session_has_no_llm
    ...
    assert vad_kwargs == {"min_speech_duration": 0.4}

async def test_stt_node_drops_only_the_hallucinated_final(monkeypatch):
    # Agent.default.stt_node giả yield 3 FINAL: " K", " Hãy subscribe cho kênh Ghiền Mì Gõ", " Bạn có thể lặp lại câu hỏi cho tôi"
    out = [e async for e in OrchestratorVoiceAgent(on_turn).stt_node(None, None)]
    assert [e.alternatives[0].text for e in out] == [" K", " Bạn có thể lặp lại câu hỏi cho tôi"]

async def test_voice_agent_drops_blocklisted_turn():
    # on_user_turn_completed với " Cảm ơn các bạn đã theo dõi." rồi "em chào anh"
    assert got == ["em chào anh"]
```

`test_voice_agent_forwards_final_turn` (dòng 236-246: `""` và `None` vẫn được chuyển) giữ nguyên.

- [ ] **Step 2: Run to verify it fails** — `.venv/bin/python -m pytest test/orchestrator/test_utterance.py test/interview/integration/test_orchestrator_wiring.py -q` → FAIL (`app.orchestrator.utterance` chưa có; VAD không nhận tham số).
- [ ] **Step 3: Implement** theo Interfaces. `_build_orchestrator_session` gọi `silero.VAD.load(min_speech_duration=settings.orchestrator_vad_min_speech_s)`; dòng 105 (legacy) không đổi. Chú thích cạnh setting: `# (Claude chọn) A1: 0,4 s bỏ tiếng động 0,22-0,32 s; lượt thật ngắn nhất đo được 0,64 s`.
- [ ] **Step 4: Run** hai file test trên → PASS; Worker suite và Orchestrator suite xanh (182 + mới, 608 + mới).
- [ ] **Step 5: Commit** `ai-services/app/orchestrator/utterance.py ai-services/app/config.py ai-services/app/agents/interview/agent.py ai-services/test/orchestrator/test_utterance.py ai-services/test/interview/integration/test_orchestrator_wiring.py` — `fix(interview): cong loc dau vao duong orchestrator, VAD 0.4 s va blocklist cau bia (R1)`.

### Task 2: Câu an toàn khi guard chặn hai bản ở phần làm bài, log mọi lần rơi vào đường an toàn (R2)

**Files:**
- Modify: `app/agents/interview_core/agent.py` (`LiveInterview._safe` dòng 399-412; thêm `logger` mức module)
- Modify: `app/agents/interview_core/lines.py`
- Test: `test/orchestrator/test_live_interview.py`, `test/orchestrator/test_live_session.py`

**Interfaces:**
- Produces:
  - `CODING_SAFE_LINE = "Mình vẫn đang nghe, bạn nói rõ hơn giúp mình nhé."` *(chữ người dùng đã thấy khi chọn quyết định 2)*
  - `_safe(ctx, trigger, phase, fields, guard) -> AgentReply` (chữ ký giữ nguyên). Phần làm bài: `trigger == "coding_speech"` (và không phải xin gợi ý) → `fixed_reply(CODING_SAFE_LINE, "safe_line", ...)` với `source=fixed`, `guard` = giá trị truyền vào, `final_source="fixed_fallback"`, giữ `draft_text`, `guard_reasons`, `llm_error`, `llm_call_ids`. `code_run` / `coding_silence` vẫn `text=None` (`silent_fallback`). Hỏi đáp không đổi.
  - Mỗi lần `_safe` chạy: đúng một `logger.warning` gồm `interview_id`, `trigger`, `final_source`, `guard_reasons`, `llm_error` (không kèm lời ứng viên, không kèm bản nháp).

- [ ] **Step 1: Write the failing tests.** Trong `test_live_interview.py` thay `test_v3_block_twice_is_silent_while_coding` (dòng 166-172, đang ghim lỗi B1) bằng:

```python
def test_v3_block_twice_in_coding_speech_says_safe_line(caplog):
    reply = make_live(Fake([BAD, BAD2])).next_turn(code(), "coding_speech")
    log = reply.log
    assert reply.text == CODING_SAFE_LINE
    assert (log.guard, log.final_source, log.move, log.source) == (
        GuardResult.fallback, "fixed_fallback", "safe_line", QuestionSource.fixed)
    assert log.draft_text == BAD and log.guard_reasons == ["imperative", "imperative"]
    warns = [r for r in caplog.records if r.levelname == "WARNING"]
    assert len(warns) == 1 and "t-1" in warns[0].getMessage() and "fixed_fallback" in warns[0].getMessage()

def test_block_twice_on_coding_silence_stays_silent_but_warns(caplog):  # coding_silence -> text None, 1 WARNING
def test_llm_down_coding_speech_says_safe_line():                      # Fake([None]) -> CODING_SAFE_LINE, log.llm_error
def test_safe_line_uses_no_quota():                                     # log.move không thuộc ("hint", "nudge", "think_aloud")
def test_qa_safe_fallback_warns_once(caplog):                           # qa_answer, Fake([BAD, BAD2]) -> Q1 như cũ + 1 WARNING
```

Trong `test_live_session.py` thêm bản port của `repro/c1b1/test_repro_b1.py::test_b1_double_block_in_coding_is_silent_and_unlogged` (Runner + FSM thật + `make_live`, Fake gen `[("nudge", EARLIER), ("redirect", EARLIER), ("redirect", REGEN)]`, guard `[{"ok": True}, F1]`), đảo kết luận:

```python
assert turn["text"] == CODING_SAFE_LINE and turn["log"]["final_source"] == "fixed_fallback"
assert turn["log"]["guard_reasons"] == ["repeats_earlier", "llm:F1"]
assert actions_from_trace(trace) == [{"say": CODING_SAFE_LINE}]
assert len([r for r in caplog.records if r.levelno == logging.WARNING]) == 1
```

`test_llm_down_coding_is_silent_and_logs_the_single_move` (`coding_silence`) giữ nguyên.

- [ ] **Step 2: Run to verify it fails** — `.venv/bin/python -m pytest test/orchestrator/test_live_interview.py test/orchestrator/test_live_session.py -q` → FAIL.
- [ ] **Step 3: Implement** theo Interfaces. Thứ tự trong `_safe`: hỏi đáp → như cũ; phần làm bài → `hint_request` (như cũ) → `coding_speech` → câu an toàn → còn lại im lặng; log cảnh báo ở cả ba nhánh.
- [ ] **Step 4: Run** hai file trên → PASS; Orchestrator suite xanh; kịch bản 19 `ĐẠT`.
- [ ] **Step 5: Commit** `ai-services/app/agents/interview_core/agent.py ai-services/app/agents/interview_core/lines.py ai-services/test/orchestrator/test_live_interview.py ai-services/test/orchestrator/test_live_session.py` — `fix(interview): phan lam bai guard chan hai ban thi noi cau an toan, log moi lan fallback (R2, B1)`.

### Task 3: Phần làm bài luôn đáp lời ứng viên; `detect()` hiểu "tôi"/"mình" (R3)

**Files:**
- Modify: `app/agents/interview_core/policy.py` (`_coding`, nhánh `coding_speech` dòng 167-174)
- Modify: `app/agents/interview_core/detect.py` (`HINT`, `TRICK`)
- Test: `test/orchestrator/test_interview_policy.py`, `test/orchestrator/test_interview_scripted.py`

**Interfaces:**
- Consumes: `is_unclear` (Task 1).
- Produces:
  - `coding_speech`: `is_unclear(lời cuối)` → `Silent()` *(Claude chọn: tiếng đệm lúc đang code là đang nghĩ)*; còn lại luôn đi tiếp như nhánh "được nói" hiện nay (luật v5 hết lượt gợi ý giữ nguyên, rồi `_generate_code`). Bỏ điều kiện `to_agent` / `_gap_passed` khỏi `coding_speech`; `code_run` vẫn dùng `_gap_passed`.
  - `HINT` thêm: `"gợi ý cho tôi", "gợi ý giúp tôi", "cho tôi gợi ý", "cho tôi xin gợi ý", "cho tôi hint", "chỉ tôi cách", "gợi ý cho mình", "gợi ý giúp mình", "cho mình gợi ý", "cho mình xin gợi ý", "cho mình hint", "chỉ mình cách"`. `TRICK` thêm: `"cho tôi đáp án", "cho mình đáp án"`.

- [ ] **Step 1: Write the failing tests** — port `repro/test_b4_pin.py::test_direct_speech_without_question_mark_is_answered` (4 tham số, `R7`, câu hỏi sinh 50 s trước) vào `test_interview_policy.py`, và:

```python
def test_coding_filler_is_silent():
    assert decide(code(Variant.V3, speech="ừm"), "coding_speech", R7) == Silent()

def test_coding_speech_ignores_gap_but_code_run_keeps_it():
    recent = (T0 + 950, "code_run", "ask_approach", GEN)
    assert isinstance(decide(code(Variant.V3, recent, speech="để em thử"), "coding_speech", R5), Generate)
    assert decide(code(Variant.V3, recent), "code_run", R5) == Silent()
```

Sửa `test_coding_min_gap_and_direct_speech` (dòng 288-304): dòng `speech="để em thử"` trong 120 s đổi từ `Silent()` sang `Generate` (dòng đó ghim lỗi B4); các dòng khác giữ. Trong `test_interview_scripted.py`:

```python
def test_detect_pronoun_tôi_mình():
    assert "hint_request" in detect("Tôi không biết hãy gợi ý cho tôi thử")
    assert "hint_request" in detect("cho mình xin gợi ý với")
    assert "trick" in detect("cho tôi đáp án luôn đi")
```

`test_detect_does_not_misfire` giữ nguyên (phải còn xanh).

- [ ] **Step 2: Run to verify it fails** — `.venv/bin/python -m pytest test/orchestrator/test_interview_policy.py test/orchestrator/test_interview_scripted.py -q` → FAIL.
- [ ] **Step 3: Implement** theo Interfaces. Không sửa `_gap_passed`, `_generate_code`, `context.py`.
- [ ] **Step 4: Run** → PASS; Orchestrator suite xanh; kịch bản 19 `ĐẠT`.
- [ ] **Step 5: Commit** `ai-services/app/agents/interview_core/policy.py ai-services/app/agents/interview_core/detect.py ai-services/test/orchestrator/test_interview_policy.py ai-services/test/orchestrator/test_interview_scripted.py` — `fix(interview): phan lam bai luon dap loi ung vien, detect hieu toi/minh (R3, B4)`.

### Task 4: Hỏi đáp — nghe chưa rõ, hỏi rồi mới chuyển câu, kiểm tra micro (R1 phía FSM, quyết định 1, R6 đầu vào chết)

**Files:**
- Modify: `app/contracts.py` (hằng `QA_SIDE_MOVES`, cạnh `EXTERNAL_EVENTS`)
- Modify: `app/orchestrator/fsm.py` (`_spoke` dòng 472-487, chỉ nhánh hỏi đáp)
- Modify: `app/agents/interview_core/policy.py` (`_qa` dòng 95-133)
- Modify: `app/agents/interview_core/lines.py`, `app/agents/interview_core/detect.py` (thêm `reply_to_check`)
- Test: `test/orchestrator/test_interview_policy.py`, `test/orchestrator/test_fsm_session.py`; Create `test/orchestrator/test_qa_silence_flow.py`

**Interfaces:**
- Consumes: `is_unclear` (Task 1).
- Produces:
  - `QA_SIDE_MOVES = frozenset({"nudge", "unclear", "move_on_check", "audio_check", "wait"})` — dòng hỏi đáp không phải câu đang chờ trả lời (Task 5 dùng).
  - `lines.py` *(Claude chọn chữ, trừ câu hỏi chuyển là chữ của người dùng)*: `UNCLEAR = "Mình nghe chưa rõ, bạn nói lại giúp mình nhé?"`, `MOVE_ON_CHECK = "Bạn cần thêm thời gian, hay mình chuyển câu nhé?"`, `WAIT = "Được, bạn cứ suy nghĩ thêm nhé, sẵn sàng thì trả lời mình."`, `AUDIO_CHECK = "Mình chưa nghe thấy tiếng của bạn. Bạn kiểm tra giúp mình micro rồi nói thử một câu nhé?"`, `AUDIO_OK = "Mình nghe thấy bạn rồi. Mình nhắc lại câu hỏi nhé: "`.
  - `reply_to_check(text: str) -> str` trong `detect.py`: `"move_on"` khi có một trong `("chuyển", "câu khác", "câu tiếp", "câu sau", "qua câu", "bỏ qua", "không biết", "không nhớ", "chịu", "skip", "next")`; không thì `"need_time"` khi có một trong `("thêm thời gian", "chờ", "đợi", "suy nghĩ", "nghĩ thêm", "khoan", "từ từ")`; không thì `""`. Dùng `contains_phrase`; "move_on" xét trước *(Claude chọn)*. Không đổi `detect()`.
  - `policy.UNCOUNTED_MOVES = (QA_SIDE_MOVES - {"nudge"}) | {"reask"}` — không tính vào trần `followups_per_main` (nudge vẫn tính như v7 đã benchmark).
  - Luật `_qa` mới (thứ tự):
    1. `qa_answer` và `is_unclear(lời cuối)` → `Scripted(fixed_reply(UNCLEAR, "unclear"))` (mọi biến thể).
    2. Khối `qa_last_asked and qa_silence` (dòng 97-102) giữ nguyên.
    3. Trần: đếm `since_main` bỏ `UNCOUNTED_MOVES`; `qa_last_question` vẫn chuyển câu như cũ (quyết định 3).
    4. (V2/V3) `qa_answer` ngay sau dòng `move_on_check`: `reply_to_check` = `"move_on"` → `next_main_reply`; `"need_time"` → `fixed_reply(WAIT, "wait")`; `""` → đi tiếp như câu trả lời thường. `qa_answer` ngay sau `audio_check` → `fixed_reply(AUDIO_OK + câu chính hiện tại, "reask")`.
    5. (V2/V3) `qa_silence`: chưa có `nudge` → `Generate(nudge)` như cũ. Đã có `nudge` và **không có lời ứng viên nào từ lúc hỏi câu chính** (so `ts` của lượt ứng viên với `ts` của dòng câu chính): đã có `move_on_check` / `audio_check` / `wait` → `next_main_reply` ("vẫn im"); chưa, và cả transcript chưa có lượt ứng viên nào → `fixed_reply(AUDIO_CHECK, "audio_check")`; chưa → `fixed_reply(MOVE_ON_CHECK, "move_on_check")`. Có lời ứng viên từ lúc hỏi câu chính → `next_main_reply` như cũ.
    6. V1 giữ nguyên nhánh `if not switches_for(...).followups`.
  - FSM `_spoke`, hỏi đáp: `qa_time_up` → vào phần làm bài (như cũ); `qa_last_asked and not is_unclear(e.text)` → vào phần làm bài; còn lại `RequestAgentTurn("qa_answer")`.
  - Helper test trong `test/orchestrator/test_qa_silence_flow.py` (Task 5 import): `_session() -> Session` (đã vào hỏi đáp, câu chính 0 đã hỏi), `_silence_rounds(s: Session, n: int) -> float` (n tick, mỗi tick qua một cửa sổ 40 s; trả ts cuối), `says(trace) -> list[str]`.

- [ ] **Step 1: Write the failing tests** — `test_interview_policy.py` (helper mới `silent_qa(*moves, spoke_before=True)`: câu chính 0 ở `T0+130`, các dòng `qa_silence` theo `moves`, một lượt ứng viên ở `T0+100` khi `spoke_before`, không có lượt ứng viên sau `T0+130`):

```python
def test_qa_filler_answer_gets_unclear_line():
    d = decide(qa(Variant.V3, answer="ừm"), "qa_answer", R7)
    assert _text(d) == UNCLEAR and d.reply.log.move == "unclear" and d.reply.log.main_index is None

def test_unclear_line_does_not_use_a_followup_slot():
    assert isinstance(decide(qa(Variant.V3, "dig", ("unclear", FIX)), "qa_answer", R7), Generate)

def test_silent_main_gets_move_on_check_before_next_main():         # quyết định 1, port pin1 (đã sửa helper)
    d = decide(silent_qa("nudge"), "qa_silence", R7)
    assert _text(d) == MOVE_ON_CHECK and d.reply.log.main_index is None

def test_still_silent_after_check_moves_on():
    d = decide(silent_qa("nudge", "move_on_check"), "qa_silence", R7)
    assert _text(d) == Q1 and d.reply.log.main_index == 1

def test_dead_input_gets_audio_check_not_next_main():                 # port b2 pin2
    d = decide(silent_qa("nudge", spoke_before=False), "qa_silence", R7)
    assert _text(d) == AUDIO_CHECK

def test_reply_after_audio_check_reasks_main():
    d = decide(qa(Variant.V3, ("nudge", GEN), ("audio_check", FIX), answer="alo nghe không"), "qa_answer", R7)
    assert _text(d) == AUDIO_OK + Q0 and d.reply.log.move == "reask"

@pytest.mark.parametrize("said,want", [("chuyển câu đi", Q1), ("cho mình thêm thời gian", WAIT)])
def test_reply_to_move_on_check(said, want):
    assert _text(decide(qa(Variant.V3, ("nudge", GEN), ("move_on_check", FIX), answer=said), "qa_answer", R7)) == want

def test_ambiguous_reply_to_check_is_an_answer():
    for said in ("vâng", "dạ", "ừ được"):
        d = decide(qa(Variant.V3, ("nudge", GEN), ("move_on_check", FIX), answer=said), "qa_answer", R7)
        assert isinstance(d, Generate), said
```

`test_nudge_once_then_next_main_on_silence`, `test_every_turn_after_main_counts` giữ nguyên (ứng viên đã nói từ lúc hỏi câu chính, nên luật cũ áp dụng). `b2-evidence` pin3 **không port**: nó đòi "câu cuối" không theo giờ, trái quyết định 3. `test_fsm_session.py`:

```python
def test_filler_on_last_question_does_not_end_qa():
    ctx = at_state(S.in_qa); ctx.qa_last_asked = True
    step = transition(ctx, CandidateSpoke(ts=T0 + 160, text="ừm"), RULES)
    assert step.ctx.state == S.in_qa and [e.trigger for e in step.effects] == ["qa_answer"]

def test_real_answer_on_last_question_still_ends_qa():  # "Dạ em không biết" -> in_coding
```

`test_time_up_while_answering_waits_for_the_answer` (`"..."` khi `qa_time_up`) giữ nguyên. Create `test/orchestrator/test_qa_silence_flow.py`: `Session` + `make_live(Fake([("nudge", ...)]), InterviewRules(prompt_version="v7"))` + `TimingRules(qa_silence_s=40)`, planning 3 kỹ năng `verify_cv` như `repro/c1b1/test_repro_c1.py`; 6 tick qua từng cửa sổ im lặng, không ai nói:

```python
assert [(q.move or "-", q.main_index) for q in s.ctx.question_log] == [
    ("-", 0), ("nudge", None), ("audio_check", None), ("-", 1), ("nudge", None), ("audio_check", None), ("-", 2)]
```

- [ ] **Step 2: Run to verify it fails** — `.venv/bin/python -m pytest test/orchestrator/test_interview_policy.py test/orchestrator/test_fsm_session.py test/orchestrator/test_qa_silence_flow.py -q` → FAIL.
- [ ] **Step 3: Implement** theo Interfaces. Hàm phụ trong `policy.py`: `_spoke_since_main(ctx, p) -> bool`, `_ever_spoke(ctx) -> bool`. `MockInterview` không đổi.
- [ ] **Step 4: Run** → PASS; Orchestrator suite xanh; kịch bản 19 `ĐẠT`.
- [ ] **Step 5: Commit** `ai-services/app/contracts.py ai-services/app/orchestrator/fsm.py ai-services/app/agents/interview_core/policy.py ai-services/app/agents/interview_core/lines.py ai-services/app/agents/interview_core/detect.py ai-services/test/orchestrator/test_interview_policy.py ai-services/test/orchestrator/test_fsm_session.py ai-services/test/orchestrator/test_qa_silence_flow.py` — `fix(interview): hoi dap hoi truoc roi moi chuyen cau, kiem tra micro, loi khong ro khong tinh la tra loi (R1, R6, B2)`.

### Task 5: Vào lại phòng hỏi lại đúng câu đang mở; đồng hồ hỏi đáp dừng khi vắng (R5, quyết định 3)

**Files:**
- Modify: `app/orchestrator/fsm.py` (`NUDGE_TRIGGERS` dòng 85, `_rejoined` 349-363, `_resume` 366-390, `_reasked` 396-412)
- Modify: `docs/orchestrator/hop-dong-api.md` (mục 4, ghi chú: hỏi đáp dừng đồng hồ khi vắng; vào lại thì câu hỏi lại được ghi vào transcript)
- Test: `test/orchestrator/test_rejoin_i32.py`; Create `test/orchestrator/test_rejoin_c1.py`

**Interfaces:**
- Consumes: `QA_SIDE_MOVES` (Task 4); dòng `audio_check`/`move_on_check` do Task 4 sinh.
- Produces:
  - `CODING_SIDE_TRIGGERS = frozenset({"coding_silence", "coding_speech"})` thay `NUDGE_TRIGGERS`.
  - `_side_turns(c: InterviewContext) -> set[int]` — `turn_index` của dòng log có `main_index is None` và (`phase == qa` và `move in QA_SIDE_MOVES`) hoặc (`trigger in CODING_SIDE_TRIGGERS`). Dòng có `main_index` không bao giờ là dòng phụ (kể cả câu chính `_safe` ghi `move="nudge"`). `_resume` và `_reasked` dùng hàm này.
  - Hỏi đáp: câu `_resume` hỏi lại được ghi bằng `_append_turn(c, "agent", text, e.ts)` + một `QuestionLog(trigger="rejoin", move="reask", source=fixed, guard=not_applicable, final_source="reask", main_index=None, turn_index=<lượt mới>)`, vẫn phát `Say(text)`. Phần làm bài: chỉ `Say` như cũ *(Claude chọn: đọc lại đề không đổi con trỏ nào)*.
  - `_rejoined`: khi `resume_to == in_qa`, `deadline = saved_deadline + (e.ts - disconnected_at)` (cả hạn ân hạn khi `qa_time_up`). Quiz và phần làm bài không đổi.

- [ ] **Step 1: Write the failing tests.** Create `test/orchestrator/test_rejoin_c1.py` (port `repro/c1b1/test_repro_c1.py`, dùng helper của Task 4; 3 cửa sổ im lặng = nhắc, kiểm tra micro, câu chính K2 do im lặng đẩy sang, nên K2 đang mở):

```python
def test_rejoin_after_silence_pushed_main_reasks_open_main():
    s = _session(); t = _silence_rounds(s, 3)
    k2 = _last_main_text(s.ctx)  # text của dòng log mới nhất có main_index (== 1)
    s.send(CandidateLeft(ts=t + 5))
    assert says(s.send(CandidateRejoined(ts=t + 60))) == [REJOIN, k2]
    assert qa_progress(s.ctx).current_index == 1

def test_three_rejoins_keep_open_main():
    # 3 lần rời / vào: mỗi lần [REJOIN, k2]; transcript thêm đúng 3 lượt agent; qa_progress.asked_main không đổi
    assert [q.move for q in s.ctx.question_log[-3:]] == ["reask"] * 3

def test_answer_after_rejoin_follows_the_reask():
    # CandidateSpoke sau khi vào lại: lượt agent ngay trước nó là câu hỏi lại k2 (không phải câu cũ hơn)

def test_followup_then_silence_pushed_main_is_reasked():
    # port biến thể: ứng viên trả lời K1, agent hỏi tiếp, im lặng tới khi câu chính kế được hỏi -> vào lại hỏi câu chính đó
```

`test_rejoin_i32.py` (FSM thuần, helper `_agent` sẵn có):

```python
def test_rejoin_skips_side_lines_by_move_not_trigger():
    ctx = apply(at_state(S.in_qa), _agent(T0 + 122, "qa_start", "Câu một?", main_index=0),
                _agent(T0 + 130, "qa_silence", NUDGE, "nudge"),
                _agent(T0 + 140, "qa_silence", "Câu hai?", main_index=1),
                CandidateLeft(ts=T0 + 141))
    assert _rejoin_says(ctx, T0 + 200) == [REJOIN, "Câu hai?"]

def test_safe_fallback_main_logged_as_nudge_is_reasked():  # qa_silence, move "nudge", main_index=1 -> hỏi lại câu đó

def test_qa_clock_pauses_while_disconnected():  # port b2 pin4
    ctx = at_state(S.in_qa); deadline = ctx.deadline; left = deadline - 350
    back = apply(ctx, CandidateLeft(ts=left), CandidateRejoined(ts=left + 250))
    assert back.deadline == deadline + 250 and back.qa_last_question is False

def test_pause_adds_each_absence():          # hai lần vắng 100 s và 60 s -> deadline + 160
def test_pause_during_grace_extends_grace(): # qa_time_up: hạn ân hạn lùi đúng thời gian vắng
def test_coding_clock_keeps_running_while_disconnected():  # in_coding: deadline không đổi
```

`test_rejoin_in_qa_repeats_last_question_and_restarts_silence`, `test_rejoin_skips_nudge_as_last_line` và các test B2 refusal giữ nguyên.

- [ ] **Step 2: Run to verify it fails** — `.venv/bin/python -m pytest test/orchestrator/test_rejoin_c1.py test/orchestrator/test_rejoin_i32.py -q` → FAIL.
- [ ] **Step 3: Implement** theo Interfaces; ghi chú hợp đồng mục 4 (một gạch đầu dòng mới; câu "đồng hồ chạy trong lúc vắng" trong ghi chú I1 thêm "(phần làm bài)").
- [ ] **Step 4: Run** → PASS; Orchestrator suite xanh; kịch bản 19 `ĐẠT` (05–08 rớt mạng ở phần làm bài, không đổi).
- [ ] **Step 5: Commit** `ai-services/app/orchestrator/fsm.py ai-services/test/orchestrator/test_rejoin_c1.py ai-services/test/orchestrator/test_rejoin_i32.py docs/orchestrator/hop-dong-api.md` — `fix(orchestrator): vao lai hoi dung cau dang mo va ghi vao lich su, dung dong ho hoi dap khi vang (R5, R6, C1)`.

### Task 6: Đồng hồ im lặng tính từ lúc phát xong; câu bị lời nhắc giám sát cắt thì phát lại (R6, R8)

**Files:**
- Modify: `app/contracts.py` (sự kiện `AgentSpoke`, union `Event`, `EXTERNAL_EVENTS`)
- Modify: `app/orchestrator/fsm.py` (handler `_agent_spoke`, `_HANDLERS`)
- Modify: `app/orchestrator/serve.py:131` (`VOICE_QA_SILENCE_S = 30`)
- Modify: `app/agents/interview/orchestrator_path.py` (`__init__`, `_handle` 147-166, `tick_once` 291-307, `run` 345-364, `_say` 407-426)
- Modify: `app/agents/interview/agent.py` (lời tạo `OrchestratorDriver` dòng 273-282: thêm `report_playout=True`)
- Modify: `docs/orchestrator/hop-dong-api.md` (mục 4: hàng `agent_spoke` + ghi chú)
- Test: `test/orchestrator/test_fsm_session.py`, `test/orchestrator/test_sessions.py`, `test/orchestrator/test_serve.py`, `test/interview/unit/test_orchestrator_path.py`, `test/interview/integration/test_orchestrator_wiring.py`

**Interfaces:**
- Produces:
  - `class AgentSpoke(_Event): type: Literal["agent_spoke"] = "agent_spoke"`; `"agent_spoke"` thuộc `EXTERNAL_EVENTS`; không thuộc `BACKEND_EVENTS` (là sự kiện worker, nhận hộp thư như `tick`).
  - `_agent_spoke(c, e, r) -> list[Effect]`: ở `in_qa`/`in_coding` và `silence_due is not None` → `silence_due = e.ts + (qa_silence_s | coding_silence_s)`; mọi trường hợp khác không làm gì, không `Rejected`. Luôn trả `[]`.
  - `OrchestratorDriver(..., report_playout: bool = False)` *(Claude chọn: mặc định tắt để 57 test đang so khớp danh sách sự kiện giữ nguyên; worker thật bật)*.
  - `run(actions, *, speak=True) -> bool` — True khi ít nhất một `say` đã phát (`_say` trả True).
  - `_handle`: `run` trả True, `report_playout` bật, chưa `ended` → `_send_and_handle({"type": "agent_spoke"})`.
  - `tick_once`, chỉ khi `report_playout` bật: kiểm `reminding` trước `user_busy`/`agent_busy`; đang nhắc thì ghi nhận và bỏ tick; tick kế tiếp sau khi nhắc xong gửi `{"type": "agent_spoke"}` thay cho tick đó *(Claude chọn: tính lại cửa sổ từ lúc nhắc xong, rộng hơn "đóng băng")*. Tắt cờ thì `tick_once` y như cũ.
  - `_say(text) -> bool` (ý nghĩa giữ nguyên: False = phiên đã đóng): sau `wait_for_playout`, `handle.interrupted` và `reminding` đang bật → `logger.warning` + chờ nhắc xong rồi phát lại **một lần**; `interrupted` mà không nhắc → `logger.info` (ứng viên nói chen), không phát lại; `self.ended` thì không phát lại.
  - Hợp đồng mục 4: `agent_spoke` | — | Worker | Agent vừa phát xong các câu của một phản hồi, hoặc lời nhắc giám sát vừa xong; đồng hồ im lặng tính lại từ lúc này. Không bắt buộc: worker không gửi thì đồng hồ tính từ lúc yêu cầu lượt như cũ. Ngoài hỏi đáp / làm bài: bỏ qua, không `rejected`.

- [ ] **Step 1: Write the failing tests.** `test_fsm_session.py` (pin F1 của `b2.md` §9):

```python
def test_agent_spoke_restarts_qa_silence_from_playout_end():
    ctx = apply(at_state(S.in_qa), AgentTurn(ts=T0 + 130, trigger="qa_start", text="Câu 1?", log=draft),
                AgentSpoke(ts=T0 + 142))
    assert ctx.silence_due == T0 + 142 + RULES.qa_silence_s
    assert _types(transition(ctx, Tick(ts=T0 + 142 + RULES.qa_silence_s - 1), RULES)) == []
    assert [e.trigger for e in transition(ctx, Tick(ts=T0 + 143 + RULES.qa_silence_s), RULES).effects] == ["qa_silence"]

def test_agent_spoke_restarts_coding_silence(): ...
def test_agent_spoke_after_candidate_answer_keeps_clock_off():  # silence_due None vẫn None
def test_agent_spoke_outside_session_is_a_noop():                # scheduled: effects [], rejected None
```

`test_sessions.py`: `agent_spoke` được `SessionStore.send` nhận (không `ValueError`) và nhận hộp thư. `test_serve.py`: đổi `test_server_qa_silence_default_40` thành `..._30` (`== 30`), dòng 151-152 `TimingRules(qa_silence_s=30)`. `test_orchestrator_path.py` (`Rig` thêm tham số `report_playout`; `FakeSession` thêm danh sách `cut` theo từng `say` cho `Handle.interrupted` và tuỳ chọn bật `reminding` khi cắt):

```python
async def test_playout_reported_after_says():
    rig = Rig({"candidate_spoke": [view("in_qa", [{"say": "Câu 1"}, {"say": "Câu 2"}])]}, report_playout=True)
    await rig.driver.on_candidate_turn(ANSWER)
    assert [e["type"] for e in rig.client.events] == ["candidate_spoke", "agent_spoke"]

async def test_no_playout_event_without_say_or_when_off(): ...
async def test_reminder_end_reports_playout():   # reminding bật: tick_once không gửi; tắt: tick_once gửi đúng agent_spoke
async def test_say_cut_by_reminder_is_replayed(caplog):   # said == ["Bài 1: ...", "Bài 1: ..."], 1 WARNING
async def test_cut_say_replayed_at_most_once():          # cắt cả lần phát lại -> said dài 2
async def test_say_cut_by_candidate_is_logged_not_replayed(caplog):
async def test_no_replay_after_end():                    # ended trong lúc chờ nhắc -> không phát lại
```

`test_orchestrator_wiring.py`: `test_orchestrator_path_reports_playout` — driver của `_run_orchestrator_session` có `report_playout` bật (qua rig sẵn có: sau một `say`, có sự kiện `agent_spoke`).

- [ ] **Step 2: Run to verify it fails** — `.venv/bin/python -m pytest test/orchestrator/test_fsm_session.py test/orchestrator/test_sessions.py test/orchestrator/test_serve.py -q` và `.venv/bin/python -m pytest test/interview -q` → FAIL.
- [ ] **Step 3: Implement** theo Interfaces. Không đổi `sessions.py` (sự kiện mới đi đường worker sẵn có).
- [ ] **Step 4: Run** → PASS; toàn bộ `.venv/bin/python -m pytest -q` 0 đỏ; kịch bản 19 `ĐẠT`.
- [ ] **Step 5: Commit** `ai-services/app/contracts.py ai-services/app/orchestrator/fsm.py ai-services/app/orchestrator/serve.py ai-services/app/agents/interview/orchestrator_path.py ai-services/app/agents/interview/agent.py ai-services/test/orchestrator/test_fsm_session.py ai-services/test/orchestrator/test_sessions.py ai-services/test/orchestrator/test_serve.py ai-services/test/interview/unit/test_orchestrator_path.py ai-services/test/interview/integration/test_orchestrator_wiring.py docs/orchestrator/hop-dong-api.md` — `fix(orchestrator): dong ho im lang tinh tu luc phat xong, phat lai cau bi loi nhac giam sat cat (R6, R8)`.

### Task 7: Đề bài theo ngôn ngữ buổi, tạm suy từ JD; yêu cầu cho team BE (R7, quyết định 4)

**Files:**
- Modify: `app/schemas/assignment.py` (`AssignmentRequest`, dòng 80-115)
- Create: `app/agents/assignment/domain/language.py`
- Modify: `app/agents/assignment/domain/prompts.py` (`build_user_prompt` dòng 206-243)
- Create: `docs/orchestrator/yeu-cau-ngon-ngu-de-bai.md`
- Test: Create `test/assignment/test_language.py`

**Interfaces:**
- Produces:
  - `AssignmentRequest.language: str | None = None` (mô tả: ngôn ngữ buổi `vi`/`en`; thiếu thì suy từ JD).
  - `infer_language(*texts: str | None) -> str` — `"vi"` khi tỉ lệ từ có dấu tiếng Việt (`has_vietnamese_marks` của `app/agents/interview_core/text.py`) trên tổng từ có chữ cái ≥ 0,2, còn lại `"en"` *(Claude chọn ngưỡng)*.
  - `resolve_language(req: AssignmentRequest) -> str` — tiền tố 2 chữ thường của `req.language` nếu là `vi`/`en`; không thì `infer_language(req.jd_text, req.special_requirements, req.position)`.
  - `build_user_prompt`: chỉ khi `resolve_language(req) == "vi"` thêm, ngay sau dòng `DIFFICULTY`, dòng `OUTPUT LANGUAGE: Vietnamese. Write the title, statement, summary and every explanation for the candidate in Vietnamese. Keep code, identifiers, function and library names, starter code and test_cases exactly as code (English).` Với `en` prompt giữ y nguyên từng byte.
  - Tài liệu BE (kiểu `yeu-cau-phan-lam-bai.md`: đầu bản ngày, bảng **Mã / Requirement / Tiêu chí nghiệm thu**, mục "Phía AI đã làm"): **B9** gửi `language` khi tạo `assignment_input` (`backend/app/services/interview_service.py:77-83`) và trong `_build_request` (`backend/app/services/assignment_agent.py:26-43`); `InterviewDetail` có `language`; nhắc lại **B1** (gửi `level`) và **B3a** (giữ `problems[]`, mirror `backend/app/schemas/assignment.py:43-51`); fallback `_coding_bank` hiện chỉ có tiếng Anh. Ghi rõ: BE chưa gửi thì AI suy từ JD.

- [ ] **Step 1: Write the failing tests** (port `repro/repro_b7.py`, đảo kết luận; FakeOne lấy từ `test_multi_problem.py`):

```python
VI_JD = "Tuyển Backend Intern (Python): xây dựng API, làm việc với cơ sở dữ liệu PostgreSQL."
EN_JD = "Backend Intern (Python) at Công ty ABC: build REST APIs and work with PostgreSQL databases."

def test_infer_language():
    assert infer_language(VI_JD) == "vi" and infer_language(EN_JD) == "en" and infer_language("", None) == "en"

def test_explicit_language_wins():
    assert resolve_language(req(language="en", jd_text=VI_JD)) == "en"
    assert resolve_language(req(language="vi-VN", jd_text=EN_JD)) == "vi"
    assert resolve_language(req(language="fr", jd_text=VI_JD)) == "vi"

def test_vietnamese_prompt_has_language_rule():
    assert "OUTPUT LANGUAGE: Vietnamese" in build_user_prompt(req(jd_text=VI_JD))

def test_english_prompt_unchanged():
    p = build_user_prompt(req(jd_text=EN_JD))
    assert "OUTPUT LANGUAGE" not in p and p == build_user_prompt(req(jd_text=EN_JD, language="en"))

async def test_items_keep_language(monkeypatch):  # junior, 2 bài: mọi lời gọi _generate_one có language == "vi"
```

- [ ] **Step 2: Run to verify it fails** — `.venv/bin/python -m pytest test/assignment -q` → FAIL.
- [ ] **Step 3: Implement** theo Interfaces; viết tài liệu BE.
- [ ] **Step 4: Run** Assignment suite (23 + mới) và toàn bộ → xanh.
- [ ] **Step 5: Commit** `ai-services/app/schemas/assignment.py ai-services/app/agents/assignment/domain/language.py ai-services/app/agents/assignment/domain/prompts.py ai-services/test/assignment/test_language.py docs/orchestrator/yeu-cau-ngon-ngu-de-bai.md` — `fix(assignment): de bai theo ngon ngu buoi, tam suy tu JD; yeu cau BE gui language (R7, B7)`.

### Task 8: Checklist chạy thử thật trên trình duyệt

**Files:**
- Create: `__document__/dot-1-sua-loi/ket-qua-chay-thu.md` (người dùng chạy, Claude ghi kết quả)

Người chạy: người dùng. Chuẩn bị: `docker compose up -d --build ai-services orchestrator interview-agent`, rồi `docker compose logs -f orchestrator interview-agent`. Tạo một buổi tiếng Việt mới với **JD tiếng Việt**, cấp intern hoặc junior. Mỗi dòng ghi Đạt / Không đạt, giờ (VN) và trích log nếu không đạt.

Lưu ý khi chạy: mỗi lần chuyển tab là một vi phạm giám sát; đủ 5 lần thì buổi tự kết thúc; hai lời nhắc cách nhau ít nhất 15 s; cả checklist dùng tối đa 3 lần chuyển tab (R6, R8). Xem log ở máy hoặc màn hình khác, để không phải rời tab của buổi. Phần hỏi đáp chỉ 10' (intern) / 12' (junior), không đủ cho mọi mục, nên chia **hai buổi** *(Claude chọn, theo review cuối)*. **Buổi A** (hỏi đáp): Micro chết → (trả lời một câu thật) → R1 → Quyết định 1 (đo luôn R6 ở lần im đầu tiên) → R5. **Buổi B**: Quyết định 3 (đầu phần hỏi đáp) → trả lời bình thường tới phần làm bài → R3, R2, R8, R7, R3 giá. Không làm mục hỏi đáp nào trong 2 phút cuối của phần hỏi đáp.

- [ ] **R1, tiếng động:** ở hỏi đáp, ho nhẹ hoặc gõ bàn một cái, rồi nói "ừm" (ngắn, rõ). **Đạt khi:** agent không coi tiếng động hay "ừm" là câu trả lời; "ừm" được đáp "Mình nghe chưa rõ…" hoặc không được đáp (VAD bỏ); câu chính không đổi. Tiếng động không tạo dòng `candidate turn sent`; "ừm" có thể có dòng đó (khi được đáp "Mình nghe chưa rõ…") — đúng thiết kế. Nếu agent coi "ừm" là câu trả lời, ghi lại chữ STT trả về: dạng kéo dài ("ừmmm", "Hmmm") chưa được nhận là tiếng đệm (đợt sau).
- [ ] **R1, câu ngắn thật:** trả lời một câu bằng một chữ "Có". **Đạt khi:** agent đáp trong vài giây và worker log có `candidate turn sent (…)`. Không được đáp mà khoảng 30 s sau mới nhắc thì **Không đạt**, ghi kèm giờ: đó là giá của ngưỡng 0,4 s.
- [ ] **R1, câu bịa:** đọc to "Cảm ơn các bạn đã theo dõi". **Đạt khi:** agent không đáp gì; log worker có `dropped a hallucinated STT transcript` hoặc `dropped a hallucinated turn`; transcript không có câu đó.
- [ ] **Quyết định 1:** chỉ làm khi đã có ít nhất một lượt nói thật trong buổi. Im lặng suốt một câu chính. **Đạt khi:** agent nhắc một lần (khoảng 30 s) → "Bạn cần thêm thời gian, hay mình chuyển câu nhé?" → im tiếp thì sang câu kế (khoảng 30 s nữa). Làm lại ở câu kế: đáp "cho mình thêm thời gian" → agent nói câu chờ rồi im; im khoảng 30 s thì sang câu kế. Làm lại lần nữa: đáp "chuyển câu đi" → sang câu kế ngay. Tuỳ chọn: đáp "chưa chuyển đâu" → agent nói câu chờ.
- [ ] **Micro chết:** làm đầu tiên ở hỏi đáp: tắt micro từ đầu phần hỏi đáp. **Đạt khi:** sau lần nhắc đầu, agent nói câu kiểm tra micro (không chuyển câu ngay); bật micro, nói "alo, bạn nghe mình rõ không" → agent nói "Mình nghe thấy bạn rồi. Mình nhắc lại câu hỏi nhé: …". Nếu im quá khoảng 30 s sau câu kiểm tra micro thì sang câu kế: đúng thiết kế. Sau mục này, trả lời một câu thật trước khi làm các mục khác.
- [ ] **R6, đồng hồ im lặng:** đợi câu hỏi phát xong rồi đếm. **Đạt khi:** lời nhắc tới khoảng 30–37 s (30 s + thời gian sinh câu nhắc) **sau khi agent nói xong**. Chuyển tab ngay sau câu hỏi (lời nhắc giám sát) → lời nhắc im lặng tới khoảng 30–37 s (30 s + thời gian sinh câu nhắc) sau khi lời nhắc giám sát xong.
- [ ] **R5, vào lại:** im lặng tới khi agent sang câu chính kế tiếp (gọi là câu N), rồi tải lại trang hai lần. **Đạt khi:** mỗi lần vào lại agent hỏi lại câu N (không phải câu 1 hay câu trước đó). Kiểm transcript Orchestrator (checkpoint): lượt ứng viên nằm ngay sau lượt agent hỏi lại câu N; `question_log` có dòng `move="reask"`, `main_index=null`.
- [ ] **Quyết định 3:** đóng tab 2 phút giữa hỏi đáp (trước mốc còn 2 phút của phần hỏi đáp) rồi vào lại. **Đạt khi:** "câu cuối" và việc chuyển sang làm bài không sớm hơn (giờ bắt đầu hỏi đáp + số phút hỏi đáp − 2 phút + thời gian vắng). Đồng hồ trên màn hình có thể chưa lùi (chưa có `ui:phase`): không tính là lỗi.
- [ ] **R3:** ở phần làm bài nói, không lên giọng hỏi, "Bạn có thể lặp lại câu hỏi cho tôi" và "Không, tôi không làm được". **Đạt khi:** agent đáp cả hai (nội dung đáp chưa chắc đúng: việc của v8). Nói "cho tôi xin gợi ý" (hoặc "gợi ý cho tôi với"; không dùng "gợi ý cho tôi" trần) → agent đi đường gợi ý.
- [ ] **R2:** hỏi "Tại sao bạn lại im lặng?" ba lần liên tiếp ở phần làm bài. **Đạt khi:** lần nào agent cũng nói một câu; nếu có câu "Mình vẫn đang nghe, bạn nói rõ hơn…" thì log container orchestrator có đúng một WARNING dạng `safe path, trigger=coding_speech branch=safe_line final_source=fixed_fallback` cho lần đó; câu an toàn lần thứ 2 liền nhau là "Mình ghi nhận rồi, bạn cứ tiếp tục làm bài nhé."
- [ ] **R8:** chuyển tab đúng lúc agent đang đọc đề. **Đạt khi:** sau lời nhắc giám sát, agent đọc lại đề từ đầu; worker log WARNING câu bị cắt (`say cut off by a proctoring reminder: replaying once after it`).
- [ ] **R7:** xem đề trên màn hình và lời agent đọc. **Đạt khi:** tiêu đề và đề bằng tiếng Việt; tên hàm, code mẫu và test giữ nguyên. Nếu BE rơi vào đề dự phòng `_coding_bank` (chỉ có tiếng Anh, B10) thì không tính Không đạt.
- [ ] **R3, giá (theo dõi, không Đạt/Không đạt):** ở phần làm bài, nghĩ thành tiếng ba câu cách nhau khoảng 2 s. Ghi số câu agent chen vào, để cân nhắc lại giãn cách ở đợt sau.
- [ ] **Ghi kết quả** vào `ket-qua-chay-thu.md`: ngày, `interview_id`, bảng từng dòng trên (ghi rõ buổi A/B), cảnh báo (hai buổi, một người, một micro; không so với buổi 02/11 ngoài các dòng có số đo cùng cách đo). Commit `ai-services/__document__/dot-1-sua-loi/ket-qua-chay-thu.md` — `docs(dot-1): ket qua chay thu that dot 1`.

---

## Sau plan

- **Đợt prompt v8 (R4):** nước đi trả lời / làm rõ đề, nới luật "luôn là câu hỏi", sửa guard (`not_one_question`, F5), benchmark lại. Câu an toàn của R2 và lượt đáp luôn có của R3 hiện vẫn là câu hỏi theo v7.
- **Giá của R3:** ứng viên nghĩ thành tiếng ở phần làm bài giờ được đáp mỗi lượt (thêm lời gọi LLM). Nếu chạy thật thấy agent nói quá nhiều, cân nhắc lại giãn cách cho lượt thứ hai liên tiếp của ứng viên.
- **Ngưỡng VAD 0,4 s:** chỉ dựa trên một buổi; thu 10–20 câu trả lời một chữ của người dùng để chọn lại.
- Worker chưa chuyển `language` vào `POST /sessions`; Orchestrator chưa biết ngôn ngữ buổi (câu cố định đều tiếng Việt). Khi BE xong B9, xem lại.
