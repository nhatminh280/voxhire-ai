# Đợt 2 sửa lỗi agent phỏng vấn: Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Sửa tại gốc S1–S8 (buổi chạy thử 04/11/2026) trên đường orchestrator của `ai-services/`, kèm một mục yêu cầu cho team FE/BE và checklist chạy thử lại.

**Architecture:** Các luật mới là hàm/lớp thuần, có test riêng: `ProctorEpisodes` (đợt giám sát) và `MicWatch` (micro ứng viên tự tắt) ở worker, `SpeechMeter` (log VAD/STT), câu cố định trong `interview_core/lines.py`. Worker chỉ báo sự kiện thô (`candidate_mic`, `candidate_spoke` có `merge`); FSM giữ mọi luật thời gian (câu nhắc micro sau 5 s, đóng băng đồng hồ im lặng, rút câu đáp chưa phát khi gộp lượt). Đường legacy không đổi: tham số mới của `_wire_proctoring` đều tuỳ chọn.

**Tech Stack:** Python 3.12, pydantic v2, FastAPI, LangGraph (sẵn có), livekit-agents 1.6.9 + livekit.rtc + silero (sẵn có), pytest (`asyncio_mode=auto`).

**Spec:** `ai-services/__document__/dot-2-sua-loi/spec.md`. Hợp đồng: `docs/orchestrator/hop-dong-api.md`. Bằng chứng (gitignore, không commit): `.superpowers/debug-2026-11-04/` (`tong-hop-nguyen-nhan.md`, `i1-audio-input.md`, `i2-proctoring.md`, `i3-latency-flow.md`, `logs/`).

## Global Constraints

- Nhánh `feat/ai-orchestrator`; không push.
- **Chỉ sửa `ai-services/` và `docs/orchestrator/`.** Không sửa `backend/`, `frontend/`, `docker-compose*.yml`, `configs/*.yml`, hạ tầng. Việc của team chỉ nằm trong `docs/orchestrator/de-xuat-be-fe.md` (Task 9).
- **Đường legacy giữ nguyên hành vi.** Không sửa `app/infra/stt/__init__.py` (`build_stt`), `AgentSession` legacy (`agent.py` dòng 103-110), `_build_turn_handling`, `_run_pacing`. `_wire_proctoring` gọi **không có** `episodes` / `on_mic_lock` phải chạy y như HEAD (Task 7 có test ghim). `MockInterview` không đổi.
- Không sửa `app/agents/interview_core/prompt_files/`. `guard.py` chỉ thêm luật miễn F1 của Task 4; `guard_rules.py` không đổi.
- Setting mới chỉ có mặc định Python trong `app/config.py` (env ghi đè); hằng số mới của worker là hằng số module.
- Biến thể V1 giữ hành vi cũ ở câu nhắc cố định (Task 4) và câu nối (Task 5); blocklist (Task 1), VAD (Task 2), gộp lượt (Task 6), giám sát (Task 7), micro (Task 8) áp mọi biến thể *(Claude chọn: vệ sinh đầu vào / không thuộc luật hỏi)*.
- Mỗi thay đổi có test đỏ trước. Test **ghim hành vi cũ** chỉ sửa ở đúng chỗ plan chỉ ra; mọi test khác giữ nguyên. Không import gì từ `.superpowers/`. Không đưa âm thanh hay transcript thật vào repo.
- Không gọi LLM/STT thật trong test (dùng `Fake`/`make_live` của `test/orchestrator/test_live_interview.py`, `FakeClient`/`FakeSession`/`Rig` của `test/interview/unit/test_orchestrator_path.py`, `_Rig`/`_Room` của `test/interview/integration/test_orchestrator_wiring.py`).
- Log mới không chứa lời ứng viên, bản nháp hay chữ câu agent; chỉ số ký tự, thời lượng, mã. Khoá API chỉ ở `.env`.
- Chú thích ngắn như code xung quanh; `(Claude chọn)` cạnh lựa chọn của Claude. Câu cố định chép **nguyên văn** từ spec mục 4.
- Đường dẫn trong mục **Files** tính từ `ai-services/`, trừ `docs/...` tính từ gốc repo; `git add` dùng đường dẫn từ gốc repo.
- Lệnh test chạy từ `ai-services/` (baseline đo trên HEAD `eddc700`):
  - Orchestrator: `.venv/bin/python -m pytest test/orchestrator -q` → **714 passed, 4 deselected**.
  - Worker: `.venv/bin/python -m pytest test/interview -q` → **202 passed**.
  - Assignment: `.venv/bin/python -m pytest test/assignment -q` → **29 passed**.
  - Toàn bộ: `.venv/bin/python -m pytest -q` → **1094 passed, 4 deselected**, 0 đỏ; sau mỗi task vẫn 0 đỏ.
  - Kịch bản: `.venv/bin/python -m app.orchestrator.run --all --quiet` → **19 dòng `ĐẠT`** (Task 8 thêm một: 20).
- Commit từ gốc repo, mỗi task một commit:
  `git -c user.name="<author-name>" -c user.email=<author-email> commit -m "<tiêu đề>" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"`.

## Review Focus

1. Rời tab và nhìn ra ngoài xen kẽ trong cùng một quãng (nhìn ra ngoài chập chờn, cách nhau 5–8 s) là **một** đợt, một vi phạm. Test: Task 7 `test_long_away_75s_is_one_episode_one_extra_reminder`.
2. Lần tắt micro của giám sát và lần `restore` sau đó không bị coi là ứng viên tự tắt/bật; ứng viên đã tự tắt trước lời nhắc thì vẫn là tắt sau lời nhắc. Test: Task 8 `test_proctor_mute_and_restore_are_not_reported`, `test_own_mute_before_reminder_survives_restore`.
3. Gộp lượt khi câu đáp cũ không rút được (câu đáp đã kết thúc hỏi đáp, hoặc phản hồi có câu hộp thư đứng trước câu đáp): không mất câu nào. Test: Task 6 `test_merge_after_qa_ended_is_a_new_turn`, `test_supersede_drops_only_the_retracted_reply_lines`.
4. Câu thật có "đăng ký kênh" / "bật chuông thông báo" không bị chặn. Test: Task 1 `test_real_answers_with_dang_ky_are_kept`.
5. Vào lại sau câu chính có câu nối hỏi lại câu trần; vào lại sau câu hỏi lại do bật micro (đó là một câu hỏi tiếp) hỏi lại đúng câu hỏi tiếp đó, không đổi thành câu chính. Test: Task 5 `test_rejoin_reasks_bare_main_without_bridge`, Task 8 `test_rejoin_after_mic_back_reask_keeps_followup`.

---

### Task 1: Họ "đăng ký kênh" trong blocklist, mẫu số bỏ tiểu từ (S8)

**Files:**
- Modify: `app/orchestrator/utterance.py` (`HALLUCINATIONS` dòng 11-22, `is_hallucination` dòng 41-52)
- Test: `test/orchestrator/test_utterance.py`

**Interfaces:**
- Produces:
  - `HALLUCINATIONS`: bỏ `"đăng ký kênh để"`; thêm `"nhấn đăng ký kênh"`, `"đăng ký kênh của mình"`, `"đăng ký kênh để ủng hộ"`, `"đăng ký kênh để không bỏ lỡ"`, `"ủng hộ kênh của mình"`, `"like và đăng ký kênh"`, `"bật chuông thông báo"`.
  - `PARTICLES: frozenset[str] = frozenset({"nhé", "nha", "nhá", "ạ"})` và cặp `("các", "bạn")`: vị trí của chúng không vào mẫu số lẫn tử số. So sau cùng `prep` với câu (câu không dấu → tiểu từ bỏ dấu).
  - `is_hallucination(text) -> bool` (chữ ký giữ nguyên): `covered − P` chia `tokens − P` ≥ `MIN_COVERAGE` (0,6); `tokens − P` rỗng → `bool(covered)`.

- [ ] **Step 1: Write the failing tests**

```python
@pytest.mark.parametrize("t", ["Nhấn đăng ký kênh của mình nhé", "Đăng ký kênh để ủng hộ kênh của mình nhé",
                               "Hãy đăng ký kênh để ủng hộ kênh của mình nhé", "Hãy like và subscribe kênh nhé",
                               "Các bạn nhớ like và subscribe nhé", "nhan dang ky kenh cua minh nhe"])
def test_dang_ky_kenh_family_is_caught(t):
    assert is_hallucination(t), t

@pytest.mark.parametrize("t", ["Em đăng ký kênh để học", "Mình đăng ký kênh Kafka để nhận message",
                               "Người dùng đăng ký kênh của mình trên hệ thống thông báo",
                               "Em có đăng ký khoá học online", "Em bật chuông thông báo cho ứng dụng"])
def test_real_answers_with_dang_ky_are_kept(t):
    assert not is_hallucination(t), t
```

Các test hiện có của file (`test_whisper_forms_are_caught` gồm "Hãy đăng ký kênh để không bỏ lỡ", `test_real_answers_with_a_phrase_inside_are_kept`, `test_real_thanks_pass_blocklist`) giữ nguyên và phải còn xanh.

- [ ] **Step 2: Run to verify it fails** — `.venv/bin/python -m pytest test/orchestrator/test_utterance.py -q` → FAIL (câu "Nhấn…" chưa bị chặn; "Em đăng ký kênh để học" đang bị chặn).
- [ ] **Step 3: Implement** theo Interfaces. Chú thích: `# (Claude chọn) S8: "Nhấn đăng ký kênh…" lọt buổi 04/11; tiểu từ không vào mẫu số (việc tồn Đợt 1)`.
- [ ] **Step 4: Run** file trên → PASS; Orchestrator suite và Worker suite xanh (worker dùng `is_hallucination` ở `stt_node`).
- [ ] **Step 5: Commit** `ai-services/app/orchestrator/utterance.py ai-services/test/orchestrator/test_utterance.py` — `fix(interview): chan ho cau bia "dang ky kenh", tieu tu khong vao mau so (S8)`.

### Task 2: VAD 0,25 s, log độ dài đoạn nói và STT rỗng (S3)

**Files:**
- Create: `app/agents/interview/speech_meter.py`
- Modify: `app/config.py:195-196`; `app/agents/interview/agent.py` (`OrchestratorVoiceAgent.stt_node`, dòng 174-185 — chỉ chỗ này)
- Test: Create `test/interview/unit/test_speech_meter.py`; Modify `test/interview/integration/test_orchestrator_wiring.py` (dòng 279)

**Interfaces:**
- Produces:
  - `Settings.orchestrator_vad_min_speech_s: float = 0.25`, chú thích `# (Claude chọn) S3: 0,4 s bỏ "Có" (~0,3 s) và làm khoảng ngừng chịu được còn ~1,1 s; 0,25 s theo quyết định 3 (04/11)`.
  - `class SpeechMeter` (`speech_meter.py`), `__init__(self, clock: Callable[[], float] = time.monotonic)`; mỗi hàm trả câu log hoặc `None`:
    - `start() -> str | None` — đoạn trước đã `end` mà chưa có `final` → `f"stt empty: no transcript for a {seg:.2f} s segment"`; ghi mốc bắt đầu.
    - `end() -> str | None` — có `start` → `f"vad segment: {seg:.2f} s"` (`seg` = end − start); không thì `None`.
    - `final(chars: int) -> str` — có `end` chưa dùng → `f"stt final: {chars} chars, {lat:.2f} s after end of speech"`; không thì `f"stt final: {chars} chars"`.
    - `close() -> str | None` — như phần "stt empty" của `start()`.
  - `stt_node`: một `SpeechMeter` mỗi lần gọi; `START_OF_SPEECH` → `start()`, `END_OF_SPEECH` → `end()`, `FINAL_TRANSCRIPT` hoặc `str` có chữ → `final(len(text))` (kể cả câu bịa bị bỏ; dòng "dropped a hallucinated…" giữ nguyên); kết thúc vòng lặp (kể cả huỷ, dùng `finally`) → `close()`. Mỗi câu khác `None` → `logger.info`. Sự kiện đọc `ev.type` (fake test có thể là `SimpleNamespace`).

- [ ] **Step 1: Write the failing tests** — `test_speech_meter.py` (đồng hồ giả là list giá trị trả lần lượt):

```python
def test_segment_and_final_are_measured():
    m = SpeechMeter(clock=iter([0.0, 1.2, 2.0]).__next__)
    assert m.start() is None and m.end() == "vad segment: 1.20 s"
    assert m.final(14) == "stt final: 14 chars, 0.80 s after end of speech"

def test_segment_without_final_is_reported_empty():
    m = SpeechMeter(clock=iter([0.0, 0.5, 3.0]).__next__)
    m.start(); m.end()
    assert m.start() == "stt empty: no transcript for a 0.50 s segment"

def test_close_reports_a_pending_empty_segment():  # start, end, close -> "stt empty: ..."
def test_final_without_end_has_no_latency():       # final(5) == "stt final: 5 chars"
```

`test_orchestrator_wiring.py`: dòng 279 đổi thành `assert vad_kwargs == {"min_speech_duration": 0.25}` (test này ghim giá trị, đổi có chủ đích); thêm:

```python
async def test_stt_node_logs_lengths_not_text(monkeypatch, caplog):
    # Agent.default.stt_node giả yield: START, END, FINAL " Có", START, END (đoạn thứ hai không có FINAL)
    caplog.set_level(logging.INFO, logger="interview-agent")
    out = [e async for e in OrchestratorVoiceAgent(None).stt_node(None, None)]
    msgs = [r.getMessage() for r in caplog.records]
    assert any(m.startswith("stt final: 3 chars") for m in msgs)
    assert any(m.startswith("stt empty: no transcript for a") for m in msgs)
    assert sum(m.startswith("vad segment: ") for m in msgs) == 2
    assert not any("Có" in m for m in msgs) and len(out) == 5
```

- [ ] **Step 2: Run to verify it fails** — `.venv/bin/python -m pytest test/interview/unit/test_speech_meter.py test/interview/integration/test_orchestrator_wiring.py -q` → FAIL.
- [ ] **Step 3: Implement** theo Interfaces.
- [ ] **Step 4: Run** → PASS; Worker suite xanh (các test `stt_node` hiện có: chỉ FINAL, không START/END, vẫn xanh).
- [ ] **Step 5: Commit** `ai-services/app/agents/interview/speech_meter.py ai-services/app/config.py ai-services/app/agents/interview/agent.py ai-services/test/interview/unit/test_speech_meter.py ai-services/test/interview/integration/test_orchestrator_wiring.py` — `fix(interview): VAD 0.25 s, log do dai doan noi, do tre va STT rong (S3)`.

### Task 3: Câu hỏi lại không tính là hỏi tiếp trong ngữ cảnh model (S7)

**Files:**
- Modify: `app/agents/interview_core/context.py` (`_status` dòng 91-105, `_qa_turns` dòng 108-137)
- Test: `test/orchestrator/test_interview_context.py`

**Interfaces:**
- Consumes: `UNCOUNTED_MOVES` của `app/agents/interview_core/policy.py` (import, không chép lại).
- Produces: `_status`: `hỏi tiếp K{n}: {len(counted)}/{followups_per_main}` với `counted` = dòng `since_main` có `move not in UNCOUNTED_MOVES`. `_qa_turns`: số "hỏi tiếp n" chỉ đánh trên dòng được tính (đếm 1, 2… theo thứ tự); dòng `move == "reask"` có nhãn `**Agent (nhắc lại):**`; dòng phụ không tính khác: `**Agent:**`. Phần còn lại của bố cục không đổi.

- [ ] **Step 1: Write the failing tests**

```python
def test_reask_after_rejoin_is_not_a_followup():
    q = "Trong Python, tìm một phần tử trong list và trong dict khác nhau thế nào?"
    ctx = apply(_qa_base(), _main(QA0, q, 0, "qa_start"), CandidateLeft(ts=QA0 + 5),
                CandidateRejoined(ts=QA0 + 30), CandidateSpoke(ts=QA0 + 40, text="Dừng lại đi"))
    out = build_context(_at(ctx, QA0 + 41, 400), "qa_answer", RULES)
    assert f"1. **Agent:** {q}\n2. **Agent (nhắc lại):** {q}\n3. **ƯV:** Dừng lại đi\n" in out
    assert "- **Trạng thái:** hỏi tiếp K1: 0/2" in out and "hỏi tiếp 1" not in out

def test_side_lines_are_not_numbered():
    # _q02() + AgentTurn qa_answer text=UNCLEAR, log move "unclear" source fixed; rồi _gen("Em chọn cột nào?")
    assert "**Agent:** Mình nghe chưa rõ" in out and "**Agent (hỏi tiếp 1):** Em chọn cột nào?" in out
    assert "hỏi tiếp K2: 1/2" in out
```

`test_qa_context_matches_q02_layout`, `test_followup_labels_and_counter`, `test_silence_shows_nudge_counter` giữ nguyên (nudge vẫn được tính).

- [ ] **Step 2: Run to verify it fails** — `.venv/bin/python -m pytest test/orchestrator/test_interview_context.py -q` → FAIL.
- [ ] **Step 3: Implement** theo Interfaces.
- [ ] **Step 4: Run** → PASS; Orchestrator suite xanh.
- [ ] **Step 5: Commit** `ai-services/app/agents/interview_core/context.py ai-services/test/orchestrator/test_interview_context.py` — `fix(interview): cau hoi lai khi vao lai khong tinh la hoi tiep trong ngu canh (S7)`.

### Task 4: Câu nhắc im lặng cố định ở hỏi đáp; guard bỏ F1 cho nước đi nhắc lại (S5)

**Files:**
- Modify: `app/agents/interview_core/lines.py`; `app/agents/interview_core/policy.py` (`_qa_silence_v2` dòng 117-125, nhánh `qa_last_asked` dòng 133-138); `app/agents/interview_core/guard.py` (`run_guard` dòng 293-338, thêm `logger` module)
- Test: `test/orchestrator/test_interview_policy.py`, `test/orchestrator/test_guard.py`, `test/orchestrator/test_live_interview.py`

**Interfaces:**
- Produces:
  - `lines.QA_NUDGES: tuple[str, ...]` = bốn câu của spec mục 4/S5, đúng thứ tự.
  - `policy.fixed_nudge(ctx: InterviewContext) -> AgentReply` — `fixed_reply(QA_NUDGES[n % 4], "nudge")`, `n` = số dòng `question_log` phần hỏi đáp có `move == "nudge"`.
  - V2/V3: `_qa_silence_v2` nhánh chưa có `nudge` và nhánh `qa_last_asked` (chưa có `nudge`) trả `Scripted(reply=fixed_nudge(ctx))` thay `Generate(phase="qa", moves=("nudge",))`. V1 giữ `V1_NUDGE`. Phần làm bài không đổi.
  - `guard.F1_WAIVED_MOVES = frozenset({"nudge", "rephrase", "redirect", "redirect_trick"})`. `run_guard`: verdict `ok=False`, `types` khác rỗng và mọi phần tử là `"F1"`, `move in F1_WAIVED_MOVES` → `GuardOutcome(ok=True, reasons=[], llm_reason=f"F1 bỏ qua (nước đi {move}): {verdict.reason}", latency_s, call_id, called_llm=True)` + `logger.info("interview %s: guard F1 waived for move %s", interview_id, move)`. Mọi trường hợp khác như cũ.

- [ ] **Step 1: Write the failing tests.** `test_interview_policy.py`:

```python
def test_first_silence_gets_fixed_nudge():  # thay test_first_silence_still_nudges (ghim Generate)
    d = decide(silent_qa(), "qa_silence", R7)
    assert _text(d) == QA_NUDGES[0] and (d.reply.log.move, d.reply.log.source) == ("nudge", FIX)

def test_fixed_nudges_rotate_without_repeat():
    # log: câu chính 0 (T0+130), qa_silence nudge (T0+170), câu chính 1 (T0+200); không ai nói sau câu chính 1
    assert _text(decide(ctx, "qa_silence", R7)) == QA_NUDGES[1]
    assert QA_NUDGES[0] != QA_NUDGES[1] and len(set(QA_NUDGES)) == 4
```

Sửa (ghim hành vi cũ): `test_nudge_once_then_next_main_on_silence` dòng 310 thành `assert _text(decide(qa(Variant.V3), "qa_silence", R5)) == QA_NUDGES[0]`; `test_last_asked_silence_nudges_once_then_ends_qa` dòng 378-379 thành `_text(d) == QA_NUDGES[0]`. `test_guard.py`:

```python
@pytest.mark.parametrize("move", sorted(F1_WAIVED_MOVES))
def test_f1_alone_is_waived_for_restating_moves(move):
    client = make_client(reply('{"ok": false, "types": ["F1"], "reason": "Hỏi lặp."}'))
    out = run_guard(GOOD, move, (move,), [], "Ngữ cảnh", client, InterviewRules(), "iv1")
    assert out.ok is True and out.reasons == [] and out.called_llm is True

def test_f1_still_blocks_other_moves():        # move "dig" -> ok False, reasons ["llm:F1"]
def test_f1_with_another_type_still_blocks():  # move "nudge", types ["F1", "F5"] -> reasons ["llm:F1", "llm:F5"]
```

`test_live_interview.py`:

```python
def test_qa_silence_nudge_never_calls_the_llm():
    fake = Fake([])
    reply = make_live(fake, InterviewRules(prompt_version="v7")).next_turn(<qa, câu chính 0, không ai nói>, "qa_silence")
    assert reply.text == QA_NUDGES[0] and fake.gen_requests == [] and fake.guard_requests == []

def test_nudge_blocked_only_by_f1_is_spoken_without_regeneration():
    fake = Fake([("nudge", GOOD)], guard=[{"ok": False, "types": ["F1"], "reason": "lặp"}])
    reply = make_live(fake, R6).next_turn(qa(), "qa_answer")
    assert reply.text == GOOD and reply.log.guard == GuardResult.passed and len(fake.gen_requests) == 1
```

(`R6` có `nudge` trong nước đi hỏi đáp; nếu `qa()` của file đã dùng nudge thì dựng ngữ cảnh chưa có nudge.)

- [ ] **Step 2: Run to verify it fails** — `.venv/bin/python -m pytest test/orchestrator/test_interview_policy.py test/orchestrator/test_guard.py test/orchestrator/test_live_interview.py -q` → FAIL.
- [ ] **Step 3: Implement** theo Interfaces. Không đổi `UNCOUNTED_MOVES` (nudge vẫn tính, spec S5).
- [ ] **Step 4: Run** → PASS; Orchestrator suite xanh (`test_qa_silence_flow.py`, `test_rejoin_c1.py` so `move`, không so chữ nhắc); kịch bản 19 `ĐẠT`.
- [ ] **Step 5: Commit** `ai-services/app/agents/interview_core/lines.py ai-services/app/agents/interview_core/policy.py ai-services/app/agents/interview_core/guard.py ai-services/test/orchestrator/test_interview_policy.py ai-services/test/orchestrator/test_guard.py ai-services/test/orchestrator/test_live_interview.py` — `fix(interview): nhac im lang hoi dap bang cau co dinh, guard bo F1 cho nuoc nhac lai (S5)`.

### Task 5: Câu nối trước câu chính khi chuyển câu; vào lại hỏi lại câu trần (S6)

**Files:**
- Modify: `app/agents/interview_core/lines.py`; `app/agents/interview_core/scripted.py` (`next_main_reply` dòng 327-341); `app/agents/interview_core/policy.py` (`_next_main_refusing` 94-101, `_qa_silence_v2`, `_qa` 128-185); `app/agents/interview_core/agent.py` (nhánh `next` dòng 130-132, `_safe` nhánh hỏi đáp dòng 206-208); `app/orchestrator/fsm.py` (`_resume` 373-402, `_reasked` 437-453); `docs/orchestrator/hop-dong-api.md` (mục 4, ghi chú vào lại)
- Test: `test/orchestrator/test_interview_policy.py`, `test/orchestrator/test_live_interview.py`, `test/orchestrator/test_rejoin_i32.py`, `test/orchestrator/test_rejoin_c1.py`

**Interfaces:**
- Produces:
  - `lines.BRIDGES = ("Cảm ơn bạn, mình sang câu tiếp theo nhé. ", "Được rồi, mình chuyển sang câu khác nhé. ", "Mình ghi nhận rồi, giờ sang câu tiếp nhé. ")`, `lines.SILENT_BRIDGES = ("Không sao, mình sang câu tiếp theo nhé. ", "Mình chuyển sang câu khác nhé. ")`, `lines.MOVE_ON_ACK = "Được rồi. "`.
  - `next_main_reply(ctx, *, bridge: str = "", **draft)`: có câu kế → `text = LAST + q` khi `qa_last_question`, không thì `bridge + q`; log không đổi (`main_index`, `final_source`…).
  - `policy.bridge_for(ctx: InterviewContext, trigger: str) -> str` — `""` khi V1 (`not switches_for(ctx.variant).followups`) hoặc `qa_last_question`; `trigger == "qa_silence"` → `SILENT_BRIDGES[a % 2]`; còn lại `BRIDGES[a % 3]`; `a = qa_progress(ctx).asked_main`.
  - Nơi dùng: `_next_main_refusing` (có tiền tố từ chối → không câu nối; không thì `bridge_for(ctx, trigger)`), `_qa_silence_v2` nhánh chuyển câu (`bridge_for(ctx, "qa_silence")`), `_qa` nhánh `reply_to_check == "move_on"` (`MOVE_ON_ACK`), nhánh `last_move == "lower"` (`bridge_for(ctx, trigger)`), `agent.py` nước `next` và `_safe` hỏi đáp (`bridge_for(ctx, trigger)`). `qa_start` và nhánh V1 gọi như cũ.
  - `fsm._bare_line(c: InterviewContext, i: int) -> str | None` — dòng log có `turn_index == i` và `main_index` hợp lệ, chữ đã nói kết thúc bằng `planned_qa(c)[main_index].text` → chữ trần đó; không thì `None`. `_resume` (hỏi đáp): `text = _bare_main(c, i) or _bare_line(c, i) or text`; `_reasked` trả `_bare_line(c, q.turn_index) or t.content`.
  - Hợp đồng mục 4: một gạch đầu dòng "Vào lại phòng hỏi lại câu chính **không kèm** câu nối, 'câu cuối' hay lời từ chối".

- [ ] **Step 1: Write the failing tests.** `test_interview_policy.py`, sửa các test ghim câu chính trần ở đường chuyển câu (asked_main = 1 nên chỉ số 1):
  - `BRIDGES[1] + Q1`: `test_every_turn_after_main_counts` (vòng `qa_answer`), `test_quota_used_plain_answer_unchanged`, `test_lower_then_next_main`.
  - `SILENT_BRIDGES[1] + Q1`: `test_every_turn_after_main_counts` (vòng `qa_silence`), `test_silence_after_two_followups_goes_to_next_main`, `test_still_silent_after_check_moves_on`, `test_still_silent_after_audio_check_moves_on`, `test_quota_used_silence_does_not_repeat_refusal`, `test_nudge_once_then_next_main_on_silence` (dòng 311).
  - `MOVE_ON_ACK + Q1`: `test_reply_to_move_on_check` (tham số "chuyển câu đi"), `test_check_context_survives_a_filler_line`.
  - Giữ nguyên: `qa_start`, mọi test V1, `LAST + Q1`, `HINT_REFUSAL_NEXT + …`, `TRICK_REFUSAL_NEXT + …`.

  Thêm:

```python
def test_bridges_rotate_by_main_index():
    one = decide(qa(Variant.V3, "clarify", "dig"), "qa_answer", R5)          # asked_main 1
    two = decide(<như trên nhưng đã hỏi câu chính 1, đang ở câu chính 1 với 2 lượt hỏi tiếp>, "qa_answer", R5)
    assert _text(one).startswith(BRIDGES[1]) and _text(two).startswith(BRIDGES[2])

def test_no_bridge_with_last_or_refusal():
    assert _text(decide(qa(Variant.V3, last=True), "qa_answer", R5)) == LAST + Q1
    assert _text(decide(qa(Variant.V3, "clarify", "dig", answer="gợi ý cho em đáp án đi"), "qa_answer", R5)) \
        == HINT_REFUSAL_NEXT + Q1
```

`test_live_interview.py`: năm chỗ `reply.text == Q1` (dòng 160, 252, 267, 295, 313: đường an toàn và nước `next`, đều `qa_answer`) đổi thành `BRIDGES[1] + Q1`. `test_rejoin_i32.py` (helper `_agent`, `_rejoin_says` sẵn có):

```python
def test_rejoin_reasks_bare_main_without_bridge():
    ctx = at_state(S.in_qa); main1 = planned_qa(ctx)[1].text
    ctx = apply(ctx, _agent(T0 + 122, "qa_start", planned_qa(ctx)[0].text, main_index=0),
                _agent(T0 + 140, "qa_silence", SILENT_BRIDGES[1] + main1, main_index=1),
                CandidateLeft(ts=T0 + 141))
    assert _rejoin_says(ctx, T0 + 200) == [REJOIN, main1]

def test_rejoin_after_refusal_reasks_bare_main():  # câu chính 1 nói là HINT_REFUSAL_NEXT + main1 -> [REJOIN, main1]
```

`test_rejoin_c1.py`: helper `_last_main_text` trả `planned_qa(ctx)[q.main_index].text` (câu trần) thay chữ trong transcript; các test dùng nó giữ nguyên.

- [ ] **Step 2: Run to verify it fails** — `.venv/bin/python -m pytest test/orchestrator/test_interview_policy.py test/orchestrator/test_live_interview.py test/orchestrator/test_rejoin_i32.py test/orchestrator/test_rejoin_c1.py -q` → FAIL.
- [ ] **Step 3: Implement** theo Interfaces.
- [ ] **Step 4: Run** → PASS; Orchestrator suite xanh. Test khác còn đỏ chỉ vì so nguyên văn câu chính ở đường chuyển câu (không phải `qa_start`/V1) thì đổi kỳ vọng thành câu nối + câu, và ghi tên test vào thân commit; đỏ vì lý do khác là lỗi. Kịch bản 19 `ĐẠT`.
- [ ] **Step 5: Commit** các file trên + `docs/orchestrator/hop-dong-api.md` — `fix(interview): cau noi truoc cau chinh khi chuyen cau, vao lai hoi lai cau tran (S6)`.

### Task 6: Gộp mảnh của một lượt nói thành một lượt, một lời đáp (S4)

**Files:**
- Modify: `app/contracts.py` (`CandidateSpoke` dòng 825-827; effect mới cạnh `Say` dòng 992-996; union `Effect` dòng 1014-1020); `app/orchestrator/fsm.py` (`_spoke` dòng 523-538, hàm phụ mới); `app/orchestrator/sessions.py` (`SessionView` dòng 53-61, `_view` dòng 290-308); `app/agents/interview/orchestrator_path.py` (`__init__`, `on_candidate_turn` dòng 286-303, hàm thuần mới); `docs/orchestrator/hop-dong-api.md` (mục 3.2 phản hồi, mục 4 `candidate_spoke` + ghi chú)
- Test: `test/orchestrator/test_fsm_session.py`, `test/orchestrator/test_sessions.py`, `test/interview/unit/test_orchestrator_path.py`

**Interfaces:**
- Produces:
  - `CandidateSpoke.merge: bool = False` — "lượt này nối tiếp lượt ứng viên trước; câu đáp lượt trước chưa được phát".
  - `class ReplyRetracted(BaseModel)`: `type: Literal["reply_retracted"] = "reply_retracted"`, `lines: int = Field(..., ge=1)`; thuộc `Effect`; `actions_from_trace` bỏ qua nó (không sửa `actions.py`); runner đưa nó vào nhánh `notifier.emit` như các effect thông báo (không sửa `runner.py`).
  - `fsm.REPLY_TRIGGERS = {S.in_qa: frozenset({"qa_answer"}), S.in_coding: frozenset({"coding_speech"})}`.
  - `fsm._merge_into_last(c: InterviewContext, e: CandidateSpoke) -> int | None` — `None` khi không gộp được (spec S4: trạng thái, `post_problem_open`, lượt ứng viên cuối cùng phần, mọi lượt sau nó là lượt agent có dòng log `turn_index` trỏ tới với `trigger` trong `REPLY_TRIGGERS[c.state]`). Gộp được: xoá các lượt đó khỏi `transcript.turns` (ở cuối, không dời chỉ số) và mọi dòng log trỏ tới chúng; dòng bị xoá có `main_index` → `qa_last_asked = False`; lượt ứng viên cuối `content += " " + e.text`, `ts = e.ts`; trả số lượt agent đã xoá.
  - `_spoke`: `e.merge` và `_merge_into_last` khác `None` → không `_append_turn`; số > 0 thì `ReplyRetracted(lines=n)` đứng đầu danh sách effect; phần còn lại của `_spoke` chạy như cũ (cả `qa_last_asked`/`is_unclear` trên chữ đã ghép). FSM không log (thuần); số câu rút nằm trong trace.
  - `SessionView.retracted: int = 0`; `_view` = tổng `lines` của các effect `reply_retracted` trong trace.
  - Driver: `self._turn_open: bool = False`, `self._merge_buf: list[str] = []`.
    - `on_candidate_turn(text)`: `_turn_open` đang bật → thêm vào `_merge_buf`, `logger.info("candidate turn held for merging (%d chars)", len(text))`, trả về. Không thì bật cờ (trước `_wait_ready()`, nên lượt tới khi chờ bootstrap cũng được gộp; `ended` sau khi chờ → tắt cờ, xoá đệm, trả về); giữ `_send_lock` suốt: gửi `{"type": "candidate_spoke", "text": text}`; lặp khi `_merge_buf` còn: nối bằng dấu cách, xoá đệm, gửi `{"type": "candidate_spoke", "text": merged, "merge": True}`, `resp = supersede(resp, nxt)`; kiểm đệm rỗng và tắt cờ **cùng một bước đồng bộ** (không `await` giữa hai việc); nhả khoá rồi `_handle(resp)`. `logger.info("candidate turn answered in %.2f s", …)` đo bằng `self._clock` từ lúc gửi tới lúc có phản hồi cuối.
    - Lỗi gửi lượt đầu: tắt cờ, xoá đệm (`logger.info` số ký tự bỏ), đường lỗi cũ (APOLOGY / end). Lỗi gửi lượt gộp: tắt cờ, xoá đệm, `_handle(resp)` của phản hồi đang giữ, rồi đường lỗi cũ.
  - `orchestrator_path.supersede(prev: dict, nxt: dict) -> dict` (thuần) — bỏ `nxt.get("retracted", 0)` hành động `say` **cuối cùng** của `prev["actions"]` (quét từ cuối, giữ hành động khác), nối `nxt["actions"]`; `state` lấy của `nxt`; `rejected` = `prev` + `nxt`.
  - Hợp đồng: `candidate_spoke` thêm `merge: bool` (tuỳ chọn, mặc định `false`) + ghi chú luật gộp (spec S4); `SessionView.retracted` ở mục 3.2.

- [ ] **Step 1: Write the failing tests.** `test_fsm_session.py` (helper mới `_reply(ts, text, trigger="qa_answer", main_index=None)` = `AgentTurn` kèm `QuestionDraft` generated):

```python
def test_merge_retracts_the_unsaid_reply():
    ctx = apply(_asked(), CandidateSpoke(ts=T0 + 140, text="Alo"), _reply(T0 + 141, "Bạn nghe rõ chứ?"))
    step = transition(ctx, CandidateSpoke(ts=T0 + 144, text="bạn nghe mình rõ không", merge=True), RULES)
    said = [t.content for t in step.ctx.transcript.turns]
    assert said[-1] == "Alo bạn nghe mình rõ không" and "Bạn nghe rõ chứ?" not in said
    assert all(q.text != "Bạn nghe rõ chứ?" for q in step.ctx.question_log)
    assert [e.type for e in step.effects] == ["reply_retracted", "request_agent_turn"] and step.effects[0].lines == 1

def test_merge_retracted_main_question_resets_last_asked():  # qa_last_question, câu đáp là câu chính (main_index) -> qa_last_asked False sau gộp
def test_merge_after_qa_ended_is_a_new_turn():                 # câu trả lời câu cuối đã sang in_coding: merge -> lượt mới, không reply_retracted
def test_merge_with_no_reply_line_joins_text():                # coding: "ừm" (câu đáp None) rồi merge "để em thử" -> một lượt "ừm để em thử", không reply_retracted
def test_merge_in_coding_retracts_coding_speech_reply():       # lines == 1
def test_merge_is_never_applied_in_the_review_window():        # post_problem_open: lượt mới như cũ
```

`test_sessions.py`:

```python
async def test_merge_reports_retracted_lines(store):
    await _join(store)
    first = await store.send("i1", {"type": "candidate_spoke", "text": "Alo"})
    merged = await store.send("i1", {"type": "candidate_spoke", "text": "bạn nghe mình rõ không", "merge": True})
    assert first.retracted == 0 and merged.retracted == 1 and len(_says(merged)) == 1
```

`test_orchestrator_path.py`:

```python
async def test_turn_during_flight_is_merged_into_one_reply():
    rig = Rig({"candidate_spoke": [view("in_qa", [{"say": "Đáp A"}]),
                                   {**view("in_qa", [{"say": "Đáp AB"}]), "retracted": 1}]})
    rig.client.delay = 0.05
    first = asyncio.create_task(rig.driver.on_candidate_turn("Alo"))
    await asyncio.sleep(0.01)
    await rig.driver.on_candidate_turn("bạn nghe mình rõ không")
    await first
    sent = [e for e in rig.client.events if e["type"] == "candidate_spoke"]
    assert [(e["text"], e.get("merge", False)) for e in sent] == [("Alo", False), ("bạn nghe mình rõ không", True)]
    assert rig.said == ["Đáp AB"]

async def test_turn_after_the_reply_arrived_is_a_new_turn():   # lượt hai sau khi lượt đầu xong: hai lần gửi không merge, said == ["Đáp A", "Đáp B"]
async def test_failed_first_send_drops_the_held_text():        # lượt đầu lỗi: APOLOGY, không có lần gửi merge
async def test_failed_merge_send_plays_the_held_reply():       # said == ["Đáp A", APOLOGY]
def test_supersede_drops_only_the_retracted_reply_lines():
    prev = view("in_qa", [{"say": "Câu hộp thư"}, {"ui": {"type": "ui:x", "payload": {}}}, {"say": "Đáp A"}])
    out = supersede(prev, {**view("in_qa", [{"say": "Đáp AB"}]), "retracted": 1})
    assert out["actions"] == [{"say": "Câu hộp thư"}, {"ui": {"type": "ui:x", "payload": {}}}, {"say": "Đáp AB"}]
def test_supersede_keeps_lines_before_the_reply():   # retracted 0 -> mọi hành động của prev rồi của nxt
```

- [ ] **Step 2: Run to verify it fails** — `.venv/bin/python -m pytest test/orchestrator/test_fsm_session.py test/orchestrator/test_sessions.py -q` và `.venv/bin/python -m pytest test/interview/unit/test_orchestrator_path.py -q` → FAIL.
- [ ] **Step 3: Implement** theo Interfaces. Không sửa `actions.py`, `runner.py`, luật giữ lời I1 của `sessions.py` (lượt gộp bị giữ vẫn được nối như cũ).
- [ ] **Step 4: Run** → PASS; toàn bộ `.venv/bin/python -m pytest -q` 0 đỏ; kịch bản 19 `ĐẠT`.
- [ ] **Step 5: Commit** các file trên — `fix(orchestrator): gop cac manh cua mot luot noi thanh mot luot, mot loi dap (S4)`.

### Task 7: Giám sát theo đợt rời, nhắc thêm một lần khi rời lâu (S1)

**Files:**
- Create: `app/agents/interview/proctor_policy.py`
- Modify: `app/agents/interview/agent.py` (`_wire_proctoring` dòng 605-763; lời gọi trong `_run_orchestrator_session` dòng 325-328)
- Test: Create `test/interview/unit/test_proctor_policy.py`; Modify `test/interview/integration/test_orchestrator_wiring.py`, `test/interview/integration/test_interviewer_wiring.py`

**Interfaces:**
- Produces:
  - `proctor_policy.py`: `EPISODE_GAP_S = 10.0`, `LONG_EPISODE_S = 30.0` *(Claude chọn)*; `STILL_AWAY: dict[str, str]` = hai câu `vi`/`en` của spec S1; `@dataclass(frozen=True) class ProctorCue: kind: str; count: int; step: Literal["start", "still"]; ending: bool`.
  - `class ProctorEpisodes`: `__init__(self, *, end_after: int, cooldown_s: float, gap_s: float = EPISODE_GAP_S, long_s: float = LONG_EPISODE_S)`; thuộc tính `count: int` (số đợt đã mở).
    - `on_signal(kind: str, now: float) -> ProctorCue | None` — đúng luật spec S1 (bản người dùng chốt 05/11): **mở đợt** khi chưa có đợt hoặc `now − last > gap_s` → `count += 1` ngay, đợt mới chưa được nhắc (`start_said = False`, nhớ `kind` mở đợt). Mỗi lần gọi (mở hay kéo dài, `last = now`), khi không đang nhắc: nếu `count >= end_after` và chưa nói lời kết thúc → đánh dấu đang nhắc, trả `ProctorCue(kind_mở_đợt, count, "start", True)` (không chờ giãn cách); nếu chưa `start_said` và `now ≥ quiet_until` → `start_said = True`, đánh dấu đang nhắc, trả `ProctorCue(kind_mở_đợt, count, "start", False)`; nếu đã `start_said`, `now − start ≥ long_s`, `now ≥ quiet_until`, chưa nhắc thêm trong đợt → đánh dấu đang nhắc, trả `ProctorCue(kind_mở_đợt, count, "still", False)`. Không thì `None` (mở trong giãn cách: `logger.info("proctoring episode %d opened during cooldown", …)` ở lớp gọi khi `count` tăng mà không có cue). Sau một cue `ending` mọi lần gọi trả `None`.
    - `reminder_done(now: float) -> None` — hết đang nhắc; `quiet_until = now + cooldown_s`.
  - `_wire_proctoring(..., on_end=None, episodes: ProctorEpisodes | None = None, on_mic_lock: Callable[[bool], None] | None = None)` (`on_mic_lock` thêm ở Task 8). `_act` thành hàm nhận `(line, ending, count, kind)`; thứ tự bên trong y như cũ. `episodes is None` → nhánh cũ nguyên vẹn. Có `episodes`: sau kiểm `severity` và `closed`, loại không có trong `_REMINDER_DATA["reminders"][lang]` → bỏ; `cue = episodes.on_signal(kind, time.monotonic())`; `None` → bỏ; `start` → `_proctor_line(cue.kind, cue.count, language)` + `logger.info("proctoring episode %d opened (%s)", …)`; `still` → `STILL_AWAY[lang]` + `logger.info("proctoring episode %d still open: one more reminder", …)`; sau khi phát xong (trong `finally`, sau `restore`) gọi `episodes.reminder_done(time.monotonic())`. `last_reminder`/`total_violations` không dùng ở nhánh này.
  - `_run_orchestrator_session` truyền `episodes=ProctorEpisodes(end_after=_PROCTOR_END_AFTER, cooldown_s=_PROCTOR_REMINDER_COOLDOWN)`.

- [ ] **Step 1: Write the failing tests** — `test_proctor_policy.py` (helper `run(p, signals, playout_s=9.0)`: duyệt `[(t, kind)]` theo thời gian; trước mỗi tín hiệu, lời nhắc đang phát mà `t ≥ lúc_xong` thì gọi `reminder_done(lúc_xong)`; mỗi cue phát `playout_s`; trả `[(t, step, count, ending)]`):

```python
def P(**kw): return ProctorEpisodes(end_after=5, cooldown_s=15.0, **kw)

def test_long_away_75s_is_one_episode_one_extra_reminder():
    sig = [(float(t), "tab_switch") for t in range(0, 73, 6)] + [(24.9, "gaze_away"), (32.9, "gaze_away"), (38.1, "gaze_away")]
    p = P()
    assert run(p, sorted(sig)) == [(0.0, "start", 1, False), (30.0, "still", 1, False)] and p.count == 1

def test_short_leaves_far_apart_are_separate_episodes():   # tín hiệu ở 0, 40, 80 -> ba "start", count 1, 2, 3
def test_releave_inside_cooldown_is_a_new_episode():       # 0 (xong 9, giãn tới 24), 20, 26 -> [(0,"start",1,False),(26,"start",2,False)], count 2
def test_releave_back_before_cooldown_counts_silently():   # 0, 20 rồi hết tín hiệu -> chỉ một cue; count 2
def test_fifth_episode_ending_ignores_cooldown():          # 4 đợt cách 60 s, đợt 5 mở trong giãn cách -> cue ending True ngay
def test_signals_while_speaking_never_cue():               # 0 rồi 3 (chưa xong) -> một cue
def test_extra_reminder_waits_for_cooldown():              # playout_s=25: tín hiệu mỗi 6 s -> "still" ở t=42
def test_fifth_episode_is_the_ending_notice():             # 5 tín hiệu cách 60 s -> cue cuối ending True; tín hiệu sau đó -> None
def test_no_extra_reminder_on_the_ending_episode():        # đợt 5 kéo dài 60 s -> không có "still"
```

`test_orchestrator_wiring.py` (khung `Sess`/`Participant` của `test_proctoring_end_calls_on_end`, `Sess.say` ghi lại câu và `reminding.is_set()`):

```python
async def test_episodes_path_speaks_once_for_repeated_signals():
    # episodes=ProctorEpisodes(end_after=5, cooldown_s=15.0); phát 3 gói tab_switch, gaze_away, tab_switch liền nhau
    assert len(sess.said) == 1 and sess.reminding_seen == [True] and not reminding.is_set()

async def test_episodes_path_reports_playout_end():   # episodes giả ghi lại: reminder_done gọi đúng 1 lần, sau say
async def test_orchestrator_session_wires_episodes(monkeypatch):
    # _Rig + monkeypatch agent_mod._wire_proctoring ghi kwargs
    assert isinstance(kwargs["episodes"], ProctorEpisodes)
```

`test_interviewer_wiring.py` (ghim legacy):

```python
async def test_legacy_proctoring_still_counts_each_reminder(monkeypatch):
    # _PROCTOR_REMINDER_COOLDOWN = 0, _PROCTOR_END_AFTER = 2, _PROCTOR_MIC_ACK_TIMEOUT = 0.001
    # hai gói phone_detected, chờ lời nhắc thứ nhất xong rồi gửi gói thứ hai -> closed được set, backend end 1 lần
```

- [ ] **Step 2: Run to verify it fails** — `.venv/bin/python -m pytest test/interview -q` → FAIL (module mới chưa có; tham số `episodes` chưa có). Test legacy mới phải **xanh ngay** (ghim hành vi HEAD).
- [ ] **Step 3: Implement** theo Interfaces. Không đổi `sample-reminder.json`, `_proctor_line`, `_wire_end_control`.
- [ ] **Step 4: Run** → PASS; Worker suite xanh (đặc biệt `test_proctoring_warning_mutes_mic_before_speaking`, `test_proctoring_end_calls_on_end`, các test R8 của `test_orchestrator_path.py`).
- [ ] **Step 5: Commit** `ai-services/app/agents/interview/proctor_policy.py ai-services/app/agents/interview/agent.py ai-services/test/interview/unit/test_proctor_policy.py ai-services/test/interview/integration/test_orchestrator_wiring.py ai-services/test/interview/integration/test_interviewer_wiring.py` — `fix(interview): giam sat tinh theo dot roi, nhac them mot lan khi roi lau, gian cach tu luc phat xong (S1)`.

### Task 8: Nhắc khi ứng viên tự tắt micro, đóng băng đồng hồ im lặng (S2)

**Files:**
- Create: `app/agents/interview/mic_watch.py`; `scenarios/18_tat_micro_noi_vun.json`
- Modify: `app/contracts.py` (sự kiện mới, union `Event`, `EXTERNAL_EVENTS`; `InterviewContext` hai trường); `app/orchestrator/config.py` (`TimingRules`); `app/orchestrator/fsm.py` (`LIVE_FIELDS`, `transition`, `_silence_nudge`, `_left`, `_resume`, `_bare_main`, `_log_reask`, handler mới, `_HANDLERS`); `app/orchestrator/sessions.py` (`next_due`); `app/agents/interview/orchestrator_path.py` (`on_mic`); `app/agents/interview/agent.py` (`_wire_proctoring` gọi `on_mic_lock`; `_run_orchestrator_session`: `MicWatch`, sự kiện phòng, `_on_participant_left`/`_back`); `docs/orchestrator/hop-dong-api.md` (mục 4)
- Test: Create `test/interview/unit/test_mic_watch.py`, `test/orchestrator/test_mic_fsm.py`; Modify `test/orchestrator/test_sessions.py`, `test/interview/unit/test_orchestrator_path.py`, `test/interview/integration/test_orchestrator_wiring.py` (`_Room` thêm `remote_participants = {}`, `_Driver` thêm `on_mic`)

**Interfaces:**
- Consumes: `_resume`, `_bare_line` (Task 5); `ProctorEpisodes`, chữ ký `_wire_proctoring` (Task 7).
- Produces:
  - `class CandidateMic(_Event)`: `type: Literal["candidate_mic"] = "candidate_mic"`, `muted: bool`. Thuộc `EXTERNAL_EVENTS`, không thuộc `BACKEND_EVENTS`.
  - `InterviewContext.mic_muted_at: float | None = None`, `mic_line_said: bool = False`; cả hai vào `LIVE_FIELDS`. `TimingRules.mic_muted_s: int = 5`.
  - `fsm.MIC_OFF = "Hình như micro của bạn đang tắt, bạn bật lên giúp mình nhé."`, `fsm.MIC_BACK = "Micro của bạn bật lại rồi, mình nhắc lại câu hỏi nhé."`.
  - `fsm._waiting(c) -> bool` (spec S2); `fsm.mic_line_due(c, r) -> float | None` = `mic_muted_at + r.mic_muted_s` khi `mic_muted_at` có, `not mic_line_said`, `c.state in (in_qa, in_coding)` và `_waiting(c)`; không thì `None`.
  - `_mic(c, e, r)` (handler `"candidate_mic"`, không bao giờ `Rejected`): tắt → đặt `mic_muted_at = e.ts` nếu chưa có, `mic_line_said = False`, trả `[]`. Bật khi chưa tắt → `[]`. Bật khi đang tắt → xoá hai trường; nếu đã nói `MIC_OFF`, đang `in_qa`/`in_coding` và `_waiting(c)` → `[Say(MIC_BACK)] + _resume(c, e, r, [], trigger="mic_back")`; không thì `silence_due` đang có → tính lại từ `e.ts` theo cửa sổ của phần; trả `[]`.
  - `transition` cho `tick`: sau `_silence_nudge`, `_mic_nudge(c, now, r, so_far, start) -> list[Effect]` — cùng điều kiện chặn như `_silence_nudge` (đã có lượt yêu cầu / đổi phần) và `mic_line_due` ≤ `now` → `mic_line_said = True`, `[Say(MIC_OFF)]`. `_silence_nudge` trả `[]` khi `mic_muted_at is not None`.
  - `_left`: xoá `mic_muted_at`, `mic_line_said`.
  - `_resume(c, e, r, fresh, trigger: str = "rejoin")` (`e` chỉ dùng `ts`, kiểu nới thành `_Event`) → `_log_reask(c, text, ts, trigger)`. `_bare_main`: điều kiện `q.trigger == "qa_answer"` thay `q.trigger != "rejoin"`.
  - `sessions.next_due`: bỏ `silence_due` khi `mic_muted_at is not None`; thêm `mic_line_due(ctx, rules)` (import từ `app.orchestrator.fsm`) khi khác `None`.
  - `class MicWatch` (`mic_watch.py`, thuần): `lock_changed(locked: bool) -> None`, `muted(is_muted: bool) -> bool | None` (trạng thái tự tắt mới cần báo, hoặc `None`), `reset() -> None`. Luật: khoá bật → xoá `forced`; tắt trong khoá → `forced = True`, `None`; bật khi `forced` (trong hay ngoài khoá) → `forced = False`, `None`; ngoài khoá, tắt khi chưa tự tắt → `True`; bật khi đang tự tắt → `False`; còn lại `None`.
  - `OrchestratorDriver.on_mic(muted: bool) -> None` (`@_never_raise`): `ended`/`away` → bỏ; `_wait_ready()`; `_send_and_handle({"type": "candidate_mic", "muted": muted})`.
  - Worker: `_wire_proctoring` gọi `on_mic_lock(True)` ngay trước `_mute_candidate`, `on_mic_lock(False)` ngay sau `_restore_candidate_mic` (cả nhánh cũ lẫn nhánh đợt; `None` thì không gọi). `_run_orchestrator_session`: `mic = MicWatch()`, truyền `on_mic_lock=mic.lock_changed`; `ctx.room.on("track_muted" / "track_unmuted" / "track_published")` với `_is_candidate(participant)` và `publication.source == rtc.TrackSource.SOURCE_MICROPHONE` (`track_published` chỉ khi `publication.muted`) → `mic.muted(...)` khác `None` thì `_spawn(driver.on_mic(state))`; sau `driver.bootstrap(view)` và trong `_on_participant_back` đọc mic của ứng viên trong `ctx.room.remote_participants` (`publication.muted`) theo cùng đường; `_on_participant_left` (rớt mạng) gọi `mic.reset()`.
  - Hợp đồng mục 4: hàng `candidate_mic` | `muted: bool` | Worker | ứng viên tự tắt/bật micro (không tính lần tắt của giám sát); ghi chú luật spec S2.
  - `scenarios/18_tat_micro_noi_vun.json` (`live_interview` v7, intern, khung của `17_llm_hong_buoi_van_chay.json`): vào phòng 3600, kiểm thiết bị 3660, `quiz` right 8 (hỏi đáp mở ở 3673), `wait` 21 (câu nhắc cố định), `candidate_mic` muted 3700, `tick` 3706, `candidate_mic` unmuted 3720, `candidate_spoke` "Alo" 3730 (lượt sinh 1: `clarify` "Câu này sẽ bị rút lại?"), `candidate_spoke` "bạn nghe mình rõ không" `merge` true 3733 (lượt sinh 2: `clarify` "Mình nghe rõ, bạn nói tiếp phần python nhé?"), `qa`, `items`. `expect`: `state` completed, `texts_include` [`QA_NUDGES[0]`, "Mình nghe rõ, bạn nói tiếp phần python nhé?"], `texts_exclude` ["Câu này sẽ bị rút lại?"], `final_sources` {"reask": 1}.

- [ ] **Step 1: Write the failing tests.** `test_mic_watch.py`:

```python
def test_own_mute_and_unmute_are_reported():
    w = MicWatch(); assert (w.muted(True), w.muted(True), w.muted(False)) == (True, None, False)

def test_proctor_mute_and_restore_are_not_reported():
    w = MicWatch(); w.lock_changed(True); assert w.muted(True) is None
    w.lock_changed(False); assert w.muted(False) is None and w.muted(True) is True

def test_restore_seen_before_unlock_is_not_reported():   # khoá, tắt, bật (trong khoá), mở khoá, bật -> toàn None
def test_own_mute_before_reminder_survives_restore():    # tự tắt True; khoá; mở khoá; bật -> False
def test_reset_forgets_state():                          # tắt True; reset; tắt -> True
```

`test_mic_fsm.py` (`_asked`-kiểu: `in_qa`, agent hỏi "Câu 1?" ở `T0+130` với log câu chính 0):

```python
def test_muted_while_waiting_says_mic_line_after_5s():
    ctx = apply(_asked(), CandidateMic(ts=T0 + 131, muted=True))
    assert _says(transition(ctx, Tick(ts=T0 + 135), RULES)) == []
    step = transition(ctx, Tick(ts=T0 + 136), RULES)
    assert _says(step) == [MIC_OFF] and _says(transition(step.ctx, Tick(ts=T0 + 140), RULES)) == []

def test_silence_nudge_frozen_while_muted():          # Tick ở T0+131+qa_silence_s+10: không request "qa_silence"
def test_unmute_after_mic_line_reasks_open_question():
    # sau MIC_OFF: CandidateMic(muted=False, ts=T0+150) -> _says == [MIC_BACK, "Câu 1?"]
    # log cuối: move "reask", trigger "mic_back"; silence_due == T0 + 150 + RULES.qa_silence_s
def test_short_mute_only_restarts_silence():          # tắt 2 s rồi bật: effects [], silence_due == lúc bật + qa_silence_s
def test_no_mic_line_while_candidate_is_answering():   # lượt cuối là ứng viên: tick +10 s -> không MIC_OFF
def test_coding_mute_is_silent_but_freezes_nudges():   # in_coding: tick sau coding_silence_s + 5 -> không say, không coding_silence
def test_review_window_mute_gets_mic_line():           # post_problem_open, câu hỏi lời giải đã hỏi -> MIC_OFF sau 5 s
def test_left_clears_mic_state():                       # CandidateLeft -> mic_muted_at None
def test_mic_event_outside_session_is_a_noop():        # scheduled: rejected None, effects []
def test_rejoin_after_mic_back_reask_keeps_followup():
    # câu chính 0, ứng viên trả lời, câu hỏi tiếp F (qa_answer, generated), tắt, MIC_OFF, bật -> hỏi lại F
    # rồi CandidateLeft, CandidateRejoined -> says == [REJOIN, F] (không phải câu chính 0)
```

`test_sessions.py`:

```python
def test_next_due_includes_mic_line_and_skips_frozen_silence():
    # ctx in_qa, lượt cuối của agent, silence_due 900, mic_muted_at 800, warned True, deadline 1000
    assert next_due(ctx, rules) == 805.0
    assert next_due(ctx.model_copy(update={"mic_line_said": True}), rules) == 1000.0
```

`test_orchestrator_path.py`: `test_mic_change_is_sent_as_candidate_mic` (`on_mic(True)` → `client.events == [{"type": "candidate_mic", "muted": True}]`), `test_mic_change_not_sent_while_away_or_ended`. `test_orchestrator_wiring.py`:

```python
async def test_candidate_mic_mute_reaches_driver(monkeypatch):
    # _Rig: emit "track_muted"(ứng viên, publication nguồn SOURCE_MICROPHONE) -> driver.mics == [True]
    # HR (identity "hr-1") hoặc nguồn camera -> không thêm gì; "track_unmuted" -> [True, False]
async def test_proctor_mute_is_not_reported_to_driver(monkeypatch):
    # gọi on_mic_lock(True) đã truyền cho _wire_proctoring, emit track_muted -> driver.mics == []
async def test_muted_mic_at_join_is_reported(monkeypatch):     # remote_participants có mic muted -> [True] sau bootstrap
def test_proctoring_calls_mic_lock_around_the_reminder():      # on_mic_lock nhận [True, False]; legacy (None) không lỗi
```

`test_orchestrator_session_wires_episodes` (Task 7) thêm `assert callable(kwargs["on_mic_lock"])`.

- [ ] **Step 2: Run to verify it fails** — `.venv/bin/python -m pytest test/orchestrator/test_mic_fsm.py test/orchestrator/test_sessions.py -q` và `.venv/bin/python -m pytest test/interview -q` → FAIL.
- [ ] **Step 3: Implement** theo Interfaces; viết kịch bản 18 và ghi chú hợp đồng.
- [ ] **Step 4: Run** → PASS; toàn bộ `.venv/bin/python -m pytest -q` 0 đỏ; kịch bản **20 `ĐẠT`**.
- [ ] **Step 5: Commit** các file trên — `fix(orchestrator): nhac khi ung vien tu tat micro, dong bang dong ho im lang, hoi lai khi bat (S2)`.

### Task 9: Yêu cầu FE/BE cho giám sát

**Files:**
- Modify: `docs/orchestrator/de-xuat-be-fe.md` (mục mới sau mục 8 "Mốc thời gian gợi ý"; gạch đầu dòng "Lõi Interview nói lời từ chối thành một lượt riêng…" trong "Việc phía AI lát 2")

Nội dung (bảng **Mã / Thay đổi / Vì sao / Tiêu chí nghiệm thu**, đầu mục ghi bản 05/11/2026 và nguồn `i2-proctoring.md` mục 1, 5D, 5G):
- **F10** (FE, `frontend/src/hooks/useProctoring.js:164-198`): `window blur` mà tab vẫn hiện (focus sang ứng dụng khác) không báo `tab_switch` mức `high`; báo mức `low` (hoặc kèm `continuing`/`episode_id` khi báo lại). Nghiệm thu: bấm sang VS Code 20 s trong khi trình duyệt vẫn hiện → không có lời nhắc.
- **F11** (FE, `InterviewRoom.jsx`): tắt `proctoringActive` khi buổi sang `saving`/`ended`. Nghiệm thu: sau `/end` không còn `POST proctor-event`.
- **B11** (BE, `backend/app/api/interviews.py:1087-1135`): `proctor-event` của buổi không `in_progress` thì bỏ qua (không ghi activity log, không phát vào phòng), trả 409. Nghiệm thu: test BE.
- Ghi rõ phía AI đã làm ở Đợt 2: worker gộp tín hiệu theo đợt (S1), nên F10 không còn bắt buộc để tránh kết thúc oan, nhưng vẫn cần để không nhắc oan.
- Gạch đầu dòng "Lõi Interview nói lời từ chối…" thêm "**Đã làm (Đợt 2, S6):** vào lại hỏi lại câu chính trần."

- [ ] **Step 1: Viết** mục trên (không đổi các mục khác).
- [ ] **Step 2: Kiểm** mã F10, F11, B11 chưa dùng trong `de-xuat-be-fe.md` (`grep -n "F10\|F11\|B11" docs/orchestrator/de-xuat-be-fe.md` trước khi sửa → không dòng nào).
- [ ] **Step 3: Commit** `docs/orchestrator/de-xuat-be-fe.md` — `docs(orchestrator): yeu cau FE/BE cho giam sat (blur, su kien sau khi ket thuc)`.

### Task 10: Checklist chạy thử thật trên trình duyệt

**Files:**
- Create: `__document__/dot-2-sua-loi/ket-qua-chay-thu.md` (người dùng chạy, Claude ghi kết quả)

Người chạy: người dùng. Chuẩn bị: `docker compose up -d --build ai-services orchestrator interview-agent`, rồi `docker compose logs -f orchestrator interview-agent`. Dùng bộ đồ test `.superpowers/test-dot-1/` (JD, special request, CV tiếng Việt, intern). **Xem log trên máy hoặc điện thoại khác**: bấm sang cửa sổ khác trên cùng máy là một đợt rời (F10 chưa làm). Ghi giờ VN mỗi lần làm A3/A4/fragment để khớp log. Mỗi dòng ghi Đạt / Không đạt, giờ, trích log nếu không đạt. Hai buổi *(Claude chọn, như Đợt 1)*: **Buổi A** hỏi đáp (A1 → A2 → A3 → A4 → A5 → A6 → A7 → A8 → mảnh → A9 hai lần); **Buổi B** giám sát và làm bài (R6 ngắn → R6 dài → B4). Không làm mục hỏi đáp nào trong 2 phút cuối phần hỏi đáp. Cả hai buổi tối đa 3 đợt rời.

- [ ] **A1, micro (a):** khi agent hỏi xong một câu, bấm tắt micro trên giao diện. **Đạt khi:** 5–7 s sau khi tắt (5 s + nhịp tick + độ trễ TTS) agent nói "Hình như micro của bạn đang tắt, bạn bật lên giúp mình nhé."; để tắt thêm 40 s: không có lời nhắc im lặng, không chuyển câu. Bật micro → "Micro của bạn bật lại rồi, mình nhắc lại câu hỏi nhé." rồi đúng câu đang hỏi. Log orchestrator có `candidate_mic` hai lần.
- [ ] **A1, micro (b):** sau khi đã trả lời ít nhất một câu thật, tắt micro ở câu kế. **Đạt khi:** như (a) (không còn bị chuyển câu vì đã nói trước đó).
- [ ] **A2:** trả lời 1–2 câu thật. **Đạt khi:** agent hỏi tiếp bình thường.
- [ ] **A3 "ừm":** nói "ừm" ngắn, rõ. **Đạt khi:** agent nói "Mình nghe chưa rõ, bạn nói lại giúp mình nhé?" hoặc không đáp; câu chính giữ nguyên. Không đáp thì ghi trong log worker có `vad segment` và `stt empty` / `stt final` quanh giờ đó không (để biết VAD hay STT bỏ).
- [ ] **A4 "Có":** trả lời một câu bằng một chữ "Có". **Đạt khi:** agent đáp trong vài giây; log worker có `stt final: … chars` và `candidate turn sent`. Không được đáp: ghi các dòng `vad segment` / `stt empty` quanh giờ đó.
- [ ] **A5 câu bịa:** đọc to "Cảm ơn các bạn đã theo dõi", rồi "Nhấn đăng ký kênh của mình nhé". **Đạt khi:** agent không đáp cả hai; log có `dropped a hallucinated`.
- [ ] **A6 im lặng:** agent hỏi xong thì bấm giờ, im hoàn toàn. **Đạt khi:** câu nhắc cố định (một trong bốn câu ở spec S5) tới **30–32 s** sau khi agent nói xong; ~30 s nữa "Bạn cần thêm thời gian, hay mình chuyển câu nhé?"; im tiếp → "Không sao, mình sang câu tiếp theo nhé." hoặc "Mình chuyển sang câu khác nhé." rồi câu kế.
- [ ] **A7:** câu kế, tới lượt mình nói "cho mình thêm thời gian". **Đạt khi:** câu chờ rồi im; ~30 s sau có câu nối im lặng rồi câu kế (không nhảy trần).
- [ ] **A8:** câu kế nữa, sau câu hỏi chuyển nói "chuyển câu đi". **Đạt khi:** "Được rồi." rồi câu kế ngay, không có "sang câu tiếp" lặp.
- [ ] **Mảnh câu:** trả lời một câu có một chỗ ngừng ~1,5 s ở giữa ("Mình đã dùng… [ngừng] … SQL để lọc dữ liệu"); lần khác, nói một câu rồi nói thêm một câu ngắn trong lúc agent còn đang nghĩ. **Đạt khi:** mỗi lần agent chỉ đáp **một** câu; log worker có `candidate turn held for merging` ở lần thứ hai; câu chính không bị nhảy.
- [ ] **A9 vào lại (hai lần):** nhớ câu agent vừa hỏi (câu N), F5, vào lại; làm hai lần, trong đó ít nhất một lần câu N là câu chính có câu nối. **Đạt khi:** cả hai lần "Chào mừng bạn quay lại, mình tiếp tục nhé." rồi câu N **không kèm** câu nối; câu trả lời sau đó không bị guard chặn hai lần (không có WARNING `safe path` ngay sau khi vào lại).
- [ ] **Độ trễ (theo dõi, không Đạt/Không đạt):** ghi `candidate turn answered in X s` của 5 lượt trả lời thường, và số lượt có `guard F1 waived`. So với buổi 04/11 chỉ ở cùng cách đo (log này mới có từ Đợt 2).
- [ ] **R6 đợt ngắn (Buổi B, hỏi đáp):** chuyển tab ~3 s rồi quay lại. **Đạt khi:** đúng một lời nhắc; log worker `proctoring episode 1 opened`; không có lời nhắc nào nữa trong 30 s sau đó.
- [ ] **R6 đợt dài:** ít nhất 30 s sau lời nhắc trước, chuyển tab và ở ngoài **40 s**. **Đạt khi:** một lời nhắc lúc rời, đúng một lời nhắc thêm ở khoảng 30–36 s ("Bạn vẫn chưa quay lại buổi phỏng vấn…"), không lời nhắc nào khác; log `proctoring episode 2 opened` và `still open: one more reminder`; buổi không kết thúc. Lời nhắc im lặng nếu có thì tới ≥ 30 s sau khi lời nhắc giám sát xong.
- [ ] **B4 cắt lời (R8 Đợt 1):** chuyển tab đúng lúc agent đang đọc đề, quay lại ngay (đợt thứ 3). **Đạt khi:** sau lời nhắc, agent đọc lại đề từ đầu một lần; log `say cut off by a proctoring reminder: replaying once after it`.
- [ ] **Ghi kết quả** vào `ket-qua-chay-thu.md`: ngày, hai `interview_id`, bảng từng dòng trên (ghi buổi A/B), số đo độ trễ, cảnh báo (hai buổi, một người, một micro; chỉ so với 04/11 ở dòng có cùng cách đo). Commit `ai-services/__document__/dot-2-sua-loi/ket-qua-chay-thu.md` — `docs(dot-2): ket qua chay thu that dot 2`.

---

## Sau plan

- **Ngưỡng VAD 0,25 s:** đọc log `vad segment` / `stt empty` / câu bịa của buổi chạy thử để chọn lại; nếu tiếng động lọt nhiều, cân nhắc lọc theo độ dài đoạn ngắn + chữ dài bất thường.
- **Endpointing 1,5 s:** chỉ chỉnh khi log cho thấy mảnh vẫn bị cắt ngoài cửa sổ gộp (sau khi agent đã đáp).
- **Lời kết thúc giám sát** nói "đã nhắc nhiều lần" về loại mở đợt 5 dù loại đó có thể chưa từng bị nhắc: đổi chữ cùng team (file `sample-reminder.json` dùng chung với legacy).
- **Race tick trước lời nhắc giám sát** (i2, E): còn, nhưng câu nhắc im lặng giờ cố định nên trả về ngay.
- **Prompt v8 (R4)** như Đợt 1; benchmark v7 không còn phản ánh nước `nudge` hỏi đáp (đã cố định).
