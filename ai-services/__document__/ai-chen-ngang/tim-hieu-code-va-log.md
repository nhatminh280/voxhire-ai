# Turn-taking in VoxHire AI screening: code and log research (21/11)

Repo: `/home/<user>/Desktop/VoxHire/ai-services`, branch `feat/ai-orchestrator` (HEAD 6ccb8c8).
Installed: `livekit-agents 1.6.9`, `livekit-plugins-silero 1.6.9`, `livekit-plugins-turn-detector 1.6.9`.

**About the evidence.** The raw logs (`/tmp/v2check/logs/*.log`, `stt5|stt6/evidence.json`) are gone. My process
can't see `/tmp/v2check`, and the scratchpad note `v2check/timelines.md` says they were lost in the 22:47 reboot. Docker
logs don't have the sessions either. Section 2–3 therefore use only the **recovered timeline** in
`scratchpad/v2check/timelines.md` (worker log lines, second resolution, written down by whoever grepped them earlier)
plus the run records `evaluation/stt_live/runs/2026-11-21-1625-m-stt6-after-task4.json` and `...-1500-m-stt5b-same-audio.json`.
Every timing there is ±1 s. Mark: **[code]** = read in source, **[test]** = reproduced in a scratch unit test,
**[log]** = recovered timeline, **[inferred]** = my reasoning.

---

## 1. How end-of-turn is decided today

### 1.1 Settings actually in effect (Vietnamese, AI screening, orchestrator path) [code]

| Knob | Value | Where |
|---|---|---|
| Session VAD | Silero, `min_speech_duration=0.25`, `min_silence_duration=0.55` (plugin default, not overridden), activation 0.5 | `app/agents/interview/voice/agent.py:614`, `app/config.py:241`; default in `silero/vad.py:63-67` |
| Turn detection | `"vad"`: forced for any `vi*` language | `app/agents/interview/room/wiring.py:63-65` |
| Endpointing | `mode=fixed`, `min_delay = silence_threshold_ms/1000 = 1.5 s`, `max_delay = max(3.0, 1.5+1.5) = 3.0 s` | `wiring.py:51-53`; `silence_threshold_ms=1500` in `app/config.py:214` and `configs/ai-services.yml:177` |
| max_delay | **unused**: it is applied only when a turn-detector model returns p < threshold (`audio_recognition.py:1601-1606`). In `"vad"` mode `_turn_detector` is None (`audio_recognition.py:256`) | — |
| Interruption | session default `enabled = barge_in = False`, `mode="vad"`, `min_duration=0.8`, `resume_false_interruption=False` | `wiring.py:54-59`, `app/config.py:215` |
| …but every orchestrator line | `session.say(text, allow_interruptions=True)` overrides the session default (`agent_activity.py:1436-1438`), so the candidate **can** cut every AI line after 0.8 s of VAD speech (`agent_activity.py:2134-2144`) | `orchestrator_path.py:1313` |
| Preemptive generation | off (there is no LLM in the LiveKit session anyway) | `wiring.py:60`, `agent.py:608-616` |
| AEC warm-up | 3.0 s without interruptions, **first** agent speech of the session only | `agent_session.py:98, 1924-1934` |
| Multilingual turn detector | installed (rev `v0.4.1-intl`), but its `languages.json` lists de,en,es,fr,hi,id,it,ja,ko,nl,pt,ru,tr,zh: **no vi** (`~/.cache/huggingface/.../87e35fcb.../languages.json`) | `wiring.py:41-48` docstring says the same |

### 1.2 Step by step, VAD to orchestrator [code]

1. **VAD START** (≥0.25 s of speech): LiveKit sets user_state "speaking" and **cancels any pending end-of-turn task**
   (`audio_recognition.py:1392`). This feeds the driver's `note_user_speaking` (`voice/session.py:189-192` →
   `orchestrator_path.py:404-409`). The stt_node also sees START (the StreamAdapter's own VAD stream on the same model),
   logged by `SpeechMeter` (`agent.py:517-524`).
2. **VAD END**: fires after 0.55 s of silence. LiveKit moves `last_speaking_time` back to the real end of speech
   (`speech_end_time = now − silence_duration − inference_duration`, `audio_recognition.py:1425`) and calls
   `_run_eou_detection(trigger="vad")` (`:1435-1439`). That returns at once when there is no transcript yet
   (`:1486`), which is the normal case here: the STT is non-streaming (Groq through `StreamAdapter`), so the
   segment's request only starts at END.
3. **STT FINAL** arrives (p50 END→text ≈ 0.63 s per `evaluation/stt_live/README.md` §Task 5). The worker's `stt_node`
   drops hallucinations, runs the ASR fixer, then yields the text (`agent.py:536-563`). LiveKit appends it to the turn
   and, if the user is not speaking, runs `_run_eou_detection(trigger="stt")` (`audio_recognition.py:1260-1265`).
4. **Bounce task**: `endpointing_delay = min_delay = 1.5`. It sleeps `1.5 + last_speaking_time − now`
   (`audio_recognition.py:1678-1686`), so the commit happens at **max(real speech end + 1.5 s, FINAL arrival)**.
   Any new VAD START before then cancels it, and the turn then keeps growing.
5. **Commit** → `on_user_turn_completed` → `deliver_turn` (`agent.py:566-606`). It picks the whole-turn re-STT text if it
   is already finished and matches. It **never waits** (`_take_whole`, `agent.py:265-288`). Then it spawns
   `driver.on_candidate_turn(text, asr, ref)`.
6. **Driver** `on_candidate_turn` (`orchestrator_path.py:930-985`):
   - if a reply to an earlier turn is still being fetched (`_turn_open`), the text goes into the S4 merge buffer
     (`:944-952`, "candidate turn held for merging");
   - else `merge = self._continuation` (R4, see 1.4), with the TTL check (`:954-967`);
   - `_send_turn` POSTs `candidate_spoke` (with `merge` if set). Under the same send lock it then sends every
     buffered fragment as `merge: true` and folds each answer in with `supersede()` (`:987-1030`, `:77-96`). It logs
     "candidate turn answered in X s".
7. **Orchestrator** (`app/orchestrator/fsm/phase2_ai.py:262-286`): appends the candidate turn, or with `merge` folds it
   into the last candidate turn via `_merge_into_last` (`:230-259`). That only works while every line after the
   last candidate turn is a reply line (`REPLY_TRIGGERS`: `qa_answer` in Q&A, `:53-55`). It removes those lines and
   emits `ReplyRetracted(lines=n)`, which the view reports as `retracted` (`store/sessions.py:923-924`). The v2 AI
   turn (the LLM reply) runs as a job, and the worker call waits for it up to `ORCH_REPLY_WAIT_S=30 s`
   (`app/orchestrator/config.py:113`). I1 (`store/sessions.py:362-366`) holds a candidate line that arrives while
   the outbox already has a `say`.
8. **Worker plays** the actions: `_handle` → `run(reply=mergeable(actions))` → `_say` → `session.say(...,
   allow_interruptions=True)` → `wait_for_playout()` (`orchestrator_path.py:629-655, 1183-1238, 1302-1342`).

### 1.3 Timeline of a normal turn end → AI voice (latency budget)

| Step | Time after real end of speech | Source |
|---|---|---|
| VAD END event | +0.55 s | silero default [code] |
| STT FINAL (segment) | ≈ +1.2 s (END + p50 0.63 s) | README Task 5 [measured offline] |
| Commit / `candidate turn sent` | **+1.5 s** (later if the FINAL is late) | `min_delay` [code] |
| Orchestrator round trip incl. LLM reply | **1.6–2.1 s** typical ("candidate turn answered in 2.1 s" / "1.6 s"); 0.1 s seen once | [log] |
| `session.say` → first audio ("speaking") | ~0.1–0.2 s (m-stt6 q1: answered at ≈19.7, playback began ≈19.7) | [log, ±1 s] |
| **Total speech end → AI voice** | **≈ 3.3–4 s**. One direct case: m-stt6 q1 part A, speech end ≈09:15:15.5 → playback ≈09:15:19.7 ≈ 4.2 s | [log, ±1 s] |

So the 1.5 s endpoint is less than half the budget. The LLM round trip is the larger part.

### 1.4 What happens when the candidate speaks again after a commit [code]

| When they resume | What the worker does | Result |
|---|---|---|
| **(a)** Before the reply comes back **and** their new speech commits before it does | S4: the fragment is buffered and sent as `merge` after the first answer. The server retracts the unplayed reply line and `supersede` drops its `say` (`orchestrator_path.py:944-952, 1012-1026`) | one turn, no AI voice. Latency is one more round trip |
| **(b)** Before the reply comes back, but their speech is still **open** (not committed) when the reply arrives | nothing holds the reply: `say` starts while they talk. LiveKit cuts it at the first VAD inference with ≥0.8 s of speech | AI voice blips/cuts, then R4 below |
| **(c)** Within `MERGE_AFTER_REPLY_S=2.5 s` of **playback start** (R4) | `_say` sees `handle.interrupted`; `_cut_window` gap ≤ 2.5 → `_continuation=True`, "reply cut off by the candidate X s after playback began" (`:1320-1338`). Their next turn is sent with `merge` → server retracts the reply | one turn in the transcript, but the candidate heard the AI start |
| After 2.5 s of playback | "say cut off by the candidate speaking: not replayed" (`:1340`) | new plain turn (not merged) |
| Cut, then only noise / hallucination | R4b replays the cut reply once after `CUT_RECOVERY_GRACE_S=1.5` (+busy wait ≤4 s) (`:497-581`) | — |
| Merge flag older than `CONTINUATION_TTL_S=10 s` | "continuation expired" → plain turn (`:958-967`) | **see §4: this is what breaks (b)** |

R7 `_ORCH_USER_QUIET_S=3.0` (`agent.py:33, 644-652`) only blocks ticks/nudges. It does not delay replies.

---

## 2. Mid-answer cuts in the two sessions

Turn indexes below refer to the evidence transcript order (0 = first agent line). Lengths are the worker's
"candidate turn sent (N chars)".

### Caused by a candidate pause

| # | Session / answer | Time (UTC) | Pause (logged gap END→next START; real silence ≈ gap + 0.3 s) | What the AI did | Transcript result |
|---|---|---|---|---|---|
| P1 | m-stt6 q1 | 09:15:17.5 commit → 09:15:19.7 reply plays | ≈3.4 s logged (part A END 09:15:16 → part B START ≈09:15:19.4) | reply arrived after 2.1 s, played, **cut 0.2 s after playback** (R4), "cut reply not replayed: text" at 09:15:21.4 | merged (55 + 147 chars → cand turn 1). Candidate heard ~0.2 s of AI voice. The q1 opening was also lost because the candidate started while the AI was still asking |
| P2 | m-stt6 q4 | commit ≈09:17:21 ("fallback (late)", 199 chars) | ≈1.8 s logged (part-1 tail END 09:17:20 → part 2 START ≈09:17:21.8). Must have been ≥1.5 s real silence, since a commit happened | AI issued a **follow-up question**. Part 2 was one continuous 12.24 s VAD segment, committed ≈09:17:35 (167 chars) | **not merged**: cand turn 13 (199 ch) / agent follow-up turn 14 / cand turn 15 (167 ch). The report text for q4 holds only part 1 (run json) |
| P3 | m-stt5b q1 | commit 07:52:14 (122 ch) → part 2 commit 07:52:27 (140 ch) | ≈2.6 s logged (END 07:52:13 → START ≈07:52:15.6) | 13 s between commits, so S4 is impossible. Must be R4 (reply cut within 2.5 s) + server `reply_retracted lines:1` | merged, one turn. AI voice started and was cut [inferred: R4 needs `handle.interrupted`] |

**Count: 3 pause-caused cuts (m-stt6: 2, m-stt5b: 1). In 3 of 3 the AI voice started over the candidate. 2 of 3
were repaired in the transcript; 1 (m-stt6 q4) was not.**

### Not a pause: late FINAL after the commit (live-run "g2" effect)

The last segment's STT FINAL reached LiveKit after its commit, so it became a second commit 1–3 s later
("whole not used (pending)" / "fallback (single)"):

| Session | Time | Result |
|---|---|---|
| m-stt6 q2 | 09:16:08 / 09:16:09 | merged (one turn) |
| m-stt6 q5 follow-up | 09:18:31 / 09:18:34 | merged |
| m-stt5b q4 | 07:54:32 / 07:54:34 | merged (364 ch) |
| m-stt5b q5 | 07:55:19 / 07:55:20 | merged |

These are most likely S4 (reply still in flight) [inferred]. The orchestrator log's second `reply_retracted` in m-stt5b
is one of these [inferred]. We can't tell whether the AI voice started for the 3-second one (09:18:34).

### Scripted pause that did not cut

**m-stt6 q5** (09:17:46–09:18:03, 6 segments, one 241-char turn). Every logged gap is ≤1.3 s. A 0.67 s segment at
≈09:18:00.3 was dropped as a hallucination, so it was a non-speech sound inside the pause. A VAD START cancels the
end-of-turn timer (`audio_recognition.py:1392`) even when the STT later drops the segment. My reading is that the noise
split the scripted pause into two pauses under 1.5 s each [inferred].

---

## 3. Pause distribution (recovered timeline only; ±1 s, so rough)

Within-answer gaps between consecutive VAD segments that stayed in one committed turn (logged gap, real silence ≈ +0.3 s):

- m-stt6: 0.43, 0.45, ~0, 0.77, 1.02, 0.6, 1.33, 0.39, 0.75, 0.92, 1.33, 0.43, 0.21, 1.28, (1.88: impossible
  without a commit, so a rounding or late-START artefact)
- m-stt5b: 0.22, 0.92, 0.89, 0.43, 0.78, 0.49, 0.53, 0.57, 0.8, 1.4, 0.44, 0.83, (2.95 in q4: same artefact)
- **Median ≈ 0.6–0.8 s; nearly all < 1.4 s.**

Pauses that caused a split: **≈1.8, 2.6, 3.4 s** logged (real ≈2.1–3.7 s).

End of answer → AI voice: **≈3.3–4.2 s** (1.5 s endpoint + 1.6–2.1 s orchestrator + ~0.1–0.2 s TTS). Only one direct
measurement, m-stt6 q1. Per-turn "answered in" values beyond 2.1 / 1.6 / 0.1 s did not survive.

**Caveat on gaps** [code, `agent.py:223` comment]: the stt_node's START is held until the previous segment's STT
request returns, so "vad segment" lengths can be short and gaps long. That is how the two impossible gaps above
appear. The session VAD that decides the commit is not delayed. To get real numbers, log the session's
`user_state_changed` timestamps (or LiveKit's debug "user turn committed" with `last_speaking_time`) per turn.

**Takeaway** [inferred, small sample: 1 speaker reading a script, 2 sessions]: intra-answer pauses sit at 0.2–1.4 s,
splitting pauses at 2–3.7 s, and the AI needs ≥3.3 s to answer anyway. So a candidate who pauses 2–3 s usually
**resumes before the reply arrives** (cases (a)/(b) in §1.4), not after it.

---

## 4. Existing mitigations, and why m-stt6 q4 still showed a visible follow-up

Existing mitigations: S4 merge buffer (fragments that commit while the reply is in flight), R4 continuation (candidate
cuts within 2.5 s of playback → `merge` → server `_merge_into_last` + `reply_retracted` → `supersede`), R4b replay, and
the late-FINAL tracking (`_held`, `undelivered_finals`).

What happened in q4. This is the best fit to the recovered times, and it is **[test]**-reproduced but not log-confirmed:

1. Part 1 committed ≈21.0. `on_candidate_turn` closed the turn speech (`_close_turn_speech`, `:957`).
2. The candidate resumed ≈21.8, **before** the reply's `say` was issued (reply ≈1.6–2.1 s after commit).
   `note_user_speaking` set `_turn_speech_at≈21.8`.
3. The reply arrived and `say` started while they spoke. LiveKit cut it. `_cut_window`: `user_at(21.8) < issued`
   → candidate time = **now** (`:1299`) → gap ≈0 → continuation set. In the same step `_say` calls
   `_close_turn_speech()` and restores `_turn_speech_at` **only if `user_at >= issued`** (`:1333-1335`). So the
   real start is wiped and `_cut_candidate_at` = cut time.
4. Part 2 was one 12.24 s segment, so no new "speaking" event reset the start. It committed ≈35.5.
   `on_candidate_turn`: `turn_at is None` → `started = clock()` (`:963`) → 35.5 − cut(≈23) ≈ 12.5 s
   > `CONTINUATION_TTL_S=10` → **"continuation expired"** → sent without `merge` → the follow-up line stays → two turns.
   Even if step 3 kept `_turn_speech_at`, the `turn_at >= self._cut_candidate_at` test at `:963` would still reject
   it, because `_cut_candidate_at` is the cut time, later than 21.8.

Scratch test (`scratchpad/ttl_check/test_ttl_scratch.py`, uses the repo's own `_cut_rig`/`_RealClient`, run with
`pytest -c pytest.ini -p no:cacheprovider`, nothing written to the repo). Reply cut at t=11.2, part 2 committed 10.5 s
after the cut:

- candidate resumed at 10.8 (before the say was issued at 11.0) → `merge [False, False]`, **expired=True**, 2 turns
- candidate resumed at 11.1 (after the say was issued) → `merge [False, True]`, expired=False, 1 turn

What would confirm it in a new live log: "continuation expired: the next speech began more than 10 s after the cut"
right before the q4 part-2 "candidate turn sent". The other possibility is "say cut off by the candidate speaking:
not replayed" (gap > 2.5 s), but that fits the times poorly.

Why the mitigations can't remove the *audible* interruption even when they work (P1, P3): S4 only buffers
**committed** fragments, and R4 only reacts **after** `say` has started and been cut. Neither checks "the candidate
is speaking right now / a segment is open" before `say` starts. So whenever the candidate resumes during the 1.6–2 s
reply wait and talks more than ~1.5 s, the AI voice starts and is cut 0.8 s+ later (VAD `min_duration`) [inferred from
code].

---

## 5. Where a smarter end-of-turn decision could go

The "never slower" rule means normal turn ends must still commit at ≤1.5 s and the reply must play as soon as it
arrives when the candidate is quiet.

| # | Place | What it does | Needs | Latency on normal ends | Constraints found |
|---|---|---|---|---|---|
| A | **Driver: don't start a reply over a speaking candidate.** `_handle`/`run` before `_say` when `reply=True` (`orchestrator_path.py:654, 1207-1214`) | When the response arrives, if `user_busy.speaking_now()` or a FINAL is pending (`turn_has_text`, `_stt_busy()`), hold the says. Set continuation so the next commit goes with `merge`. If they go quiet with no text, play the held reply (reuse R4b replay/guard) | Signals already exist (`_UserBusy.speaking_now`, `undelivered_finals`, `stt_in_flight`). Only for `mergeable` responses. Mind M1 generation numbers | **0**: the candidate is silent at that moment, so it plays at once | Covers (b) directly, the q4 case and the 0.2 s blips. A 0.25 s VAD START lag means a resume in the last ~0.25 s before the reply still gets cut |
| B | **Fix the R4 TTL start** (`_say:1333-1335` and `on_candidate_turn:963`) | Keep the speech start that began after the previous turn closed, even when it began before `say` was issued, and compare it with the cut time correctly | small code change + the scratch test as a regression test | 0 | Restores the merge in q4 (transcript). The AI voice still blips, so pair it with A |
| C | **Custom LiveKit turn detector** passed as `turn_detection=` in `_build_turn_handling` (`wiring.py:63-65`), implementing the `_TurnDetector` protocol (`livekit/agents/voice/turn.py:36-52`: `supports_language`, `unlikely_threshold`, `predict_end_of_turn(chat_ctx)`) | Predict "answer incomplete" from the turn text so far (plus the last AI line, since `say` adds to chat ctx by default, `agent_session.py:1409`). p < threshold → wait `max_delay` (e.g. 3–3.5 s) instead of `min_delay` | A fast Vietnamese classifier (rules on trailing words / sentence shape, or a small model). Runs on FINAL arrival (≈+1.2 s after speech end), so ~0.3 s of headroom before the 1.5 s deadline; a slower predictor delays every commit (`audio_recognition.py:1678-1686` sleeps only the remainder) | 0 if fast and correct. Could even let "complete" turns use min_delay < 1.5 | No vi in LiveKit's multilingual model. Mistakes on "complete" answers cost +1.5–2 s. Changing `min_delay` also moves the whole-turn re-STT budget (README: ~0.95 s window at 1.5 s) |
| D | **Per-question endpoint** via `session.update_options(endpointing_opts=...)` (`agent_session.py:1317-1340`) | Longer `min_delay` only for questions that invite long answers (behavioural/project) | question type from the orchestrator view | slower on those questions | breaks "never slower" for those turns |
| E | **Orchestrator LLM decides "incomplete"** (phase2_ai `_react_to_speech` / the AI-turn job) | The reply LLM also returns "answer cut mid-thought": reply with a short hold/backchannel or nothing, and let the next turn merge | prompt + contract change (`retracted`/merge already exist server-side) | 0 for complete answers | Decides ≥3.3 s after speech end, after most 2–3 s pauses are over. Useful only when the candidate stays silent. A spoken backchannel still talks over a resume |
| F | **LiveKit `endpointing.mode="dynamic"`** (built into 1.6.9, `endpointing.py:48-266`) | Learns `min_delay` upward from the user's intra-utterance pauses (EMA, floor min_delay, ceiling max_delay) | config only | **slower for all turns** once learned | Violates the rule. Its "immediate interruption" learning needs agent speech to start ≤ max_delay after the utterance (here ≈3.5–4 s > 3.0), so that path wouldn't fire [inferred] |
| G | **Speculative orchestrator call** at VAD END/FINAL, before the 1.5 s commit | Buys back ~1 s that a longer hold could spend | an orchestrator "draft turn" API that doesn't apply the FSM until confirmed | faster | large change to FSM/outbox/I1 semantics |

Recommendation [inferred]: **A + B first**. They are worker-only, add zero latency on normal ends, and target the
observed failure: the candidate resumes during the reply wait. **C** comes later if you want to shorten splits that
happen while the candidate stays silent. **D/F** conflict with the "never slower" rule.

Other constraints found:
- `barge_in=false` in config is misleading for this path: `allow_interruptions=True` on every `say` overrides it [code].
- `"manual"` turn detection would turn off LiveKit's audio-activity interruption entirely (`agent_activity.py:280-283`),
  so it isn't a cheap way in.
- A dropped-hallucination noise inside a pause still resets the end-of-turn timer (VAD START), which by luck protected
  m-stt6 q5 [inferred].
