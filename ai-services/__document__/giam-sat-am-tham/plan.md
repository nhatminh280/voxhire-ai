# Giám sát âm thầm — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The interview worker never speaks, mutes or ends a session because of cheating signals; it groups high-severity
signals into checkpoints, shows them to HR only, and pushes them to the backend (upsert by id).

**Architecture:** A pure `app/proctor/checkpoints.py` turns signals into checkpoints with the existing `merge_signals`. The
worker's `_wire_proctoring` (shared by the Orchestrator path and the legacy path) is rewritten to a silent recorder that
publishes to the HR identity only and pushes changed checkpoints through `BackendClient` (coalesced, single-flight, final
push on close). The Orchestrator only loses `WarnCandidate`. Backend/frontend changes are proposals in the docs.

**Tech Stack:** Python 3.12, pydantic v2, LiveKit Agents 1.6.9, httpx, pytest.

**Spec:** `ai-services/__document__/giam-sat-am-tham/spec.md` (commit 2f5d897). Builder check: `.superpowers/sdd/giam-sat-builder-check.md`.

## Global Constraints

- No path may play audio, mute the candidate mic, or call `end_interview` because of a proctoring signal (Orchestrator path
  and legacy path, `episodes` or not).
- The candidate receives nothing proctoring-related from the worker: every proctoring publish uses
  `_ui_publish_to(room, payload, [_hr_identity(interview_id)])`.
- Only `severity == "high"` signals become checkpoints. Only server-relayed `proctor:violation` packets are accepted
  (`_sender_is_server`, unchanged).
- Logs, checkpoints and notes carry counts, kinds, times only — never candidate speech.
- Episode definition: `app/proctor/episodes.merge_signals(records, gap_s)` with `gap_s = 10.0` (`EPISODE_GAP_S`, same value as
  `TimingRules.episode_gap_s`; import one constant, do not copy the number).
- `checkpoint_id = f"{interview_id}:{kind}:{start_ts:.3f}"`.
- Do not edit `backend/`, `frontend/`, `docker-compose*.yml`, `configs/`, `.env`. Never print/source `.env`; no `load_dotenv`.
- Settings `proctoring_max_violations`, `proctoring_cooldown_seconds`, `proctoring_allow_interruptions`,
  `proctoring_tab_return_events` stay in `app/config.py` (team configs set them) but no longer change behaviour; say so in
  their field comments.
- Tests: `(ulimit -v 4000000; timeout 1500 .venv/bin/python -m pytest -q)` from `ai-services/`, 0 failures; orchestrator
  scenarios `.venv/bin/python -m app.orchestrator.run --all --quiet` all ĐẠT.
- Commits: `git -c user.name="<author-name>" -c user.email=<author-email> commit`, trailer
  `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`; stage only the task's files; no push.

## Review Focus

1. Candidate reloads mid-session (new worker job): `t0` and every `checkpoint_id` stay the same, so the backend upsert merges
   — pinned by `test_t0_survives_a_new_job` (Task 3).
2. Backend down / 404 / slow: the session never blocks or raises; unsent checkpoints go with the next push; close is bounded
   — `test_push_failure_keeps_pending`, `test_close_push_is_bounded` (Task 3).
3. Browser re-reports every 0.25 s: one HTTP request per burst, not per signal — `test_burst_is_coalesced` (Task 3).
4. Spoofed `proctor:violation` from a participant is still dropped — `test_participant_violation_is_dropped` (Task 3).
5. ≥ `proctoring_max_violations` episodes: the session keeps running, nothing spoken —
   `test_many_episodes_never_end_the_session` (Task 3, both paths).

---

### Task 1: Checkpoint model and book (pure)

**Files:**
- Modify: `app/contracts.py` (add `ProctorCheckpoint` next to `ProctorEpisode`)
- Create: `app/proctor/checkpoints.py`
- Test: `test/orchestrator/test_checkpoints.py`

**Interfaces:**
- Produces: `class ProctorCheckpoint(BaseModel)`: `checkpoint_id: str`, `kind: str`, `start_ts: float`, `end_ts: float`,
  `start_s: float`, `end_s: float`, `n_signals: int`, `note: str`.
- Produces: `note_for(kind: str, n_signals: int, duration_s: float) -> str` — Vietnamese fixed templates per kind
  (`tab_switch` "Chuyển tab", `gaze_away` "Nhìn ra ngoài màn hình", `multiple_monitors` / other kinds a generic
  "Tín hiệu giám sát: {kind}"), e.g. `"Nhìn ra ngoài màn hình (3 tín hiệu trong khoảng 14 giây)"`, and for one signal
  `"Chuyển tab (1 tín hiệu)"`. Use the browser's real kind names from `frontend/src/hooks/useProctoring.js`.
- Produces: `class CheckpointBook`:
  - `__init__(self, interview_id: str, t0: float, gap_s: float = EPISODE_GAP_S)`
  - `add(self, kind: str, severity: str, ts: float | None, now: float) -> ProctorCheckpoint | None` — ignores non-high (returns
    None); `ts None` → `now`; returns the checkpoint the signal opened or extended.
  - A returned checkpoint is "new" (just opened) when its `n_signals == 1`.
  - `all(self) -> list[ProctorCheckpoint]` (start order), `count(self) -> int` (= number of checkpoints).
  - `take_dirty(self) -> list[ProctorCheckpoint]` — checkpoints changed since the last take (each at its latest state),
    clears the set; `put_back(self, cps: list[ProctorCheckpoint]) -> None` — marks them dirty again (failed push).
  - Signals are stored as `SignalRecord`s and checkpoints rebuilt with `merge_signals` (sort by `ts` first: relay reorder).
    `start_s = start_ts - t0`, `end_s = end_ts - t0`, rounded to 0.1, never negative (clamp at 0).

- [ ] **Step 1: Write the failing tests** (`test/orchestrator/test_checkpoints.py`)
```python
def test_high_signals_group_per_kind():      # gaze 0,3,6 + tab 4 -> 2 checkpoints; gaze n=3 end 6; ids f"iv:{kind}:{start:.3f}"
def test_gap_opens_a_new_checkpoint():        # gaze 0 and 11 (gap 10) -> 2 checkpoints
def test_info_signals_are_ignored():          # add(..., "info", ...) returns None; count()==0
def test_missing_ts_uses_now():               # ts=None, now=t0+5 -> start_s == 5.0
def test_out_of_order_signal_still_merges():  # ts 5 then 3 -> one checkpoint start 3 end 5
def test_start_s_is_relative_and_never_negative():  # t0=100, ts=99 -> start_s 0.0
def test_take_dirty_and_put_back():           # add 2 -> take 2 -> take 0 -> extend one -> take 1 (latest n) -> put_back -> take 1
def test_note_never_contains_detail_text():   # detail is not an input at all; note for n=1 and n=3 match the templates
```
- [ ] **Step 2:** `.venv/bin/python -m pytest test/orchestrator/test_checkpoints.py -q` → FAIL (module missing).
- [ ] **Step 3:** Implement as in Interfaces.
- [ ] **Step 4:** Same command → PASS; full suite 0 failures.
- [ ] **Step 5: Commit** `feat(proctor): moc giam sat (checkpoint) gom tu tin hieu, thuan, khong I/O`.

### Task 2: BackendClient upsert

**Files:** Modify `app/infra/backend_client.py`; Test `test/interview/unit/test_backend_client_checkpoints.py` (same patterns as `test_backend_client_auth.py`).

**Interfaces:**
- Consumes: `ProctorCheckpoint` (Task 1).
- Produces: `async def upsert_proctor_checkpoints(self, interview_id: str, checkpoints: list[ProctorCheckpoint]) -> bool` —
  `POST {base}/{interview_id}/proctor-checkpoints`, body `{"checkpoints": [cp.model_dump() ...]}`, service-key headers like
  the other calls; True on 2xx; False (one `logger.warning` with status code / exception type and the number of checkpoints,
  nothing else) on any error. Never raises.

- [ ] **Step 1: Tests** (httpx `MockTransport` or the pattern the existing client tests use):
  `test_upsert_posts_the_checkpoints_with_the_service_key`, `test_upsert_404_returns_false_and_logs_counts_only`,
  `test_upsert_network_error_returns_false`.
- [ ] **Step 2–4:** FAIL → implement → PASS; full suite green.
- [ ] **Step 5: Commit** `feat(infra): backend client gui moc giam sat (upsert)`.

### Task 3: Silent `_wire_proctoring` (both paths)

**Files:**
- Modify: `app/agents/interview/agent.py` (`_wire_proctoring` and its two call sites, lines ~241 and ~817)
- Modify: `app/agents/interview/room_counter.py` (generic value save for `t0`)
- Modify: `app/config.py` (field comments only, see Global Constraints)
- Test: `test/interview/integration/test_proctoring_silent.py` (new); update/remove the old proctoring tests that assert
  speech, mute, cooldown escalation or ending (list each removed test in the report with the reason).

**Interfaces:**
- Consumes: `CheckpointBook`, `ProctorCheckpoint`, `note_for` (Task 1); `BackendClient.upsert_proctor_checkpoints` (Task 2);
  `_ui_publish_to`, `_hr_identity`, `_sender_is_server` (existing).
- Produces (room messages, HR identity only):
  - `ui:proctor_count` `{"type": "ui:proctor_count", "count": int, "kind": str | None}` (no `max`, no `ending`).
  - `ui:proctor_checkpoint` `{"type": "ui:proctor_checkpoint", "checkpoint": <ProctorCheckpoint dict>}` when a checkpoint
    opens.
  - `ui:proctor_checkpoints` `{"type": "ui:proctor_checkpoints", "checkpoints": [...]}` (full list) + the count, sent to HR
    when a participant with identity `_hr_identity(interview_id)` joins.
- Produces (room metadata): key `proctor_t0` (float, wall-clock seconds) — read at wiring; if absent, set to `time.time()`
  and save (same chained, failure-only-logged pattern as `persist_count`). `PROCTOR_KEY` count persistence is removed
  (the count is `book.count()`; a reloaded job starts its own book — the backend union holds the earlier checkpoints).
- Behaviour:
  - On an accepted high `proctor:violation`: `cp = book.add(...)`; publish count + (if new) the checkpoint to HR;
    schedule a push.
  - Push: single-flight task; when it starts it takes `book.take_dirty()`, calls `upsert_proctor_checkpoints`; on False
    `book.put_back(...)`; if more became dirty meanwhile, run again after `PUSH_DEBOUNCE_S = 1.0` *(Claude chose)*. So a
    burst becomes ≤ 2 requests.
  - On close (`closed` set / job shutdown — use the place the worker already runs its shutdown hooks): one final push of
    `book.all()` bounded by `FINAL_PUSH_TIMEOUT_S = 3.0` *(Claude chose)*; after it, no more pushes.
  - Nothing else: no `session.say`, no `_publish_mic_control`, no `clear_user_turn`/`commit_user_turn`, no
    `driver.pause/resume`, no `reminding`, no `end_interview`, no timers.
- Parameters of `_wire_proctoring` that only served reminders (`reminding`, `episodes`, `on_mic_lock`, `pending_turn`,
  `turn_has_text`, `on_committed_turn`, `reminder_due`, `on_turn_cleared`, `driver`, `on_end`) are removed here; callers stop
  passing them. Leave the objects they came from in place (Task 4 removes the dead code behind them).

- [ ] **Step 1: Failing tests** (`test_proctoring_silent.py`; fake room/session/backend like the existing proctoring tests):
```python
def test_violation_is_silent_for_the_candidate():   # no say, no mic control publish, no clear/commit turn, no whole-room publish
def test_hr_gets_count_and_checkpoint():           # publish_data with destination_identities == ["hr-<id>"], payload types as above
def test_many_episodes_never_end_the_session():    # 2 * proctoring_max_violations separate episodes -> end_interview never called, closed not set; run for episodes path AND legacy wiring
def test_info_and_tab_return_do_nothing():          # severity info / kind tab_return -> no publish, no push
def test_participant_violation_is_dropped():        # non-server sender -> ignored
def test_burst_is_coalesced():                      # 20 signals in 0.5 s (same kind) -> upsert called <= 2 times, last call holds n_signals 20
def test_push_failure_keeps_pending():              # upsert returns False then True -> second call carries the failed checkpoints
def test_close_pushes_the_full_list_once():         # close -> one upsert with book.all(); later signals -> no push
def test_close_push_is_bounded():                   # upsert hangs -> close returns within FINAL_PUSH_TIMEOUT_S + 0.5
def test_t0_survives_a_new_job():                    # metadata already has proctor_t0=1000.0 -> start_s computed from 1000.0, not now
def test_hr_join_gets_the_full_list():              # participant hr-<id> connects -> ui:proctor_checkpoints + ui:proctor_count to HR only
def test_logs_carry_no_detail_text():               # caplog: the violation's "detail" string never appears
```
- [ ] **Step 2:** run the new file → FAIL.
- [ ] **Step 3:** Implement. Keep `_sender_is_server` and the `control:mic` spoof handling that is unrelated to reminders
  only if something else still mutes the mic; if proctoring was the only muter, drop the reassert path and say so.
- [ ] **Step 4:** new file PASS; full suite 0 failures; scenarios all ĐẠT.
- [ ] **Step 5: Commit** `feat(interview): giam sat am tham — khong nhac, khong tat mic, khong ket thuc buoi; moc gui HR va backend`.

### Task 4: Remove the dead reminder machinery

**Files:** `app/agents/interview/agent.py`, `app/agents/interview/orchestrator_path.py`, `app/agents/interview/proctor_policy.py`,
`app/agents/interview/room_counter.py`, their tests.

- Remove what Task 3 left without a caller: `ProctorEpisodes`/`ProctorCue`/`STILL_AWAY` (delete `proctor_policy.py` if
  nothing else imports it), `_proctor_line`/`_REMINDER_DATA` if unused, the G2/G2-C driver side
  (`_hold_for_reminder`, `_due_hold`, `_stale_gen`, `reminder_due`, the `reminding` flag where only reminders set it),
  `PROCTOR_KEY` count helpers if unused. Before deleting each symbol, `codegraph_callers` it; anything still called by
  non-proctoring code stays (report it).
- `pending_turn` / `has_pending_turn` / undelivered-FINAL tracking stays if the R4/R4b merge or `lost_turns` logic still uses
  it (it does for turn merging — check, do not assume).
- [ ] **Step 1:** list the symbols with their callers in the report (before).
- [ ] **Step 2:** delete; delete or rewrite the tests that only exercised them (list them).
- [ ] **Step 3:** full suite 0 failures; scenarios ĐẠT; `grep -rn "session.say\|end_interview" app/agents/interview` shows no
  proctoring caller.
- [ ] **Step 4: Commit** `refactor(interview): bo co che nhac nho giam sat da chet (G2, G2-C, ProctorEpisodes)`.

### Task 5: Orchestrator `WarnCandidate` + docs

**Files:** `app/orchestrator/fsm.py` (`_episodes`), `app/orchestrator/run.py` (printing), `app/contracts.py` (remove the
`WarnCandidate` effect if nothing else uses it), `test/orchestrator/test_fsm_session.py:302` and scenario expectations;
`docs/orchestrator/hop-dong-api.md`, `docs/orchestrator/de-xuat-be-fe.md`, `docs/orchestrator/lo-trinh-tinh-nang.md`.

- `_episodes` emits only `NotifyHr(kind="episode", ...)` per episode (no `WarnCandidate`).
- `hop-dong-api.md`: new section "3.7 Mốc giám sát (worker → backend)" with the `ProctorCheckpoint` fields, the upsert rule,
  the three room message types (HR only), `start_s` zero = `proctor_t0` in room metadata, and that the worker does NOT send
  `signal_received` (B2 stays the backend's).
- `de-xuat-be-fe.md`: B14 (route + upsert + read route), F14 (ObserveRoom live list from `ui:proctor_checkpoint` /
  `ui:proctor_checkpoints`; HR review list), F15 (InterviewRoom drops `ProctorBadge`), each with the test the team can run,
  same table format as B13/F13.
- `lo-trinh-tinh-nang.md`: part B → done (link spec); part C gains "khi B2 có: buổi có mốc kết thúc ở `awaiting_review`, HR xác
  nhận trên trang review".
- [ ] **Step 1:** update the FSM test first (expects no `warn_candidate`) → FAIL; implement → PASS; scenarios ĐẠT.
- [ ] **Step 2: Commit** `feat(orchestrator): bo canh bao ung vien khi co dot gian lan; hop dong moc giam sat (B14/F14/F15)`.

### Task 6: Live suite expectations

**Files:** `evaluation/live_session/scoring.py`, `evaluation/live_session/metrics.py` (if a counter is needed),
`evaluation/live_session/tests/*`, `evaluation/live_session/scenarios*` (S2/S3/S4 descriptions).

- S2/S3/S4 keep posting `gaze_away` at the same moments; checks become: no reminder spoken (`reminders_spoken == 0`), no cut,
  answer delivered (no lost turn), the reply still comes.
- New check in session A: after all scenarios the session was not ended by proctoring (≥ 3 posts happened; `ended_by_error`
  false and no worker log line `ending interview` / no `end_interview` from proctoring).
- Add a counter from the new worker logs: `proctoring checkpoints pushed / failed` (counts only).
- Rescore saved evidence `asr-on1` and confirm only the S2/S3/S4 check names change (old runs had reminders, so they now
  fail those checks — expected, say so in the report).
- [ ] **Step 1–3:** tests first, implement, `evaluation/live_session/tests` green.
- [ ] **Step 4: Commit** `fix(eval): bo live kiem giam sat am tham (khong nhac, khong ket thuc buoi)`.
- Live run itself (paid) is the controller's step after the user approves the estimate.
