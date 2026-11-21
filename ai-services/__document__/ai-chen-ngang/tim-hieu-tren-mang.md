# End-of-turn detection for a Vietnamese voice interviewer on LiveKit Agents 1.6.x

Research date: 2026-11-21. Raw downloads are in `scratchpad/raw/`, plus the livekit-agents 1.6.4 wheel unpacked in `scratchpad/pkgs/agents16/x/` (read-only inspection, no repo touched).
Tags: [VERIFIED-DOC] = read in the primary doc/model card today. [VERIFIED-CODE] = read in the livekit-agents 1.6.4 wheel source. [VENDOR] = vendor-reported number, not independent. [UNVERIFIED] = inference or not confirmed.

## 0. Mechanism in LiveKit 1.6.4 that matters most (read from source)

[VERIFIED-CODE] `livekit/agents/voice/audio_recognition.py` `_run_eou_detection` (about lines 1311-1530) and `voice/turn.py`:

- On every final transcript (our non-streaming STT gives one per VAD segment), the session calls `turn_detector.predict_end_of_turn(chat_ctx)` with the transcript added as the last user message, then reads `unlikely_threshold(language)`.
- `endpointing_delay = min_delay`. If `probability < unlikely_threshold`, then `endpointing_delay = max_delay`. Then it sleeps `endpointing_delay - (now - last_speaking_time)`, and the turn commits if the user did not speak again.
- The model call happens inside that wait, so a 10-30 ms classifier adds no latency to a normal turn. Normal turns still commit at `min_delay` after the last speech. Only turns judged "unfinished" wait up to `max_delay`.
- If `supports_language(lang)` is false, the detector is skipped and only `min_delay` applies. The log says "Turn detector does not support language ...".
- Any object matching the `_TurnDetector` protocol can be passed as `turn_handling={"turn_detection": obj}`. It needs `supports_language`, `unlikely_threshold`, `predict_end_of_turn(chat_ctx, *, timeout)`, plus the `model` and `provider` properties. The protocol name has a leading underscore, so it is private and may change between versions [UNVERIFIED for 1.8.x].
- This means a custom Vietnamese detector (rules, NAMO, a small LLM) fits the 1.6.4 design without touching the framework, and it does not lengthen the normal reply delay.
- `StopResponse` exists in 1.6.4 (`llm/tool_context.py`). It can be raised in `on_user_turn_completed` to skip a reply.
- `session.update_options(endpointing_opts={...})` changes `min_delay`/`max_delay` at runtime, for example per interview question. (Docs: https://docs.livekit.io/reference/agents/turn-handling-options.md, fetched 2026-11-21.)

## 1. LiveKit options

### 1a. Text turn detector (`livekit-plugins-turn-detector`, `MultilingualModel`, `EnglishModel`)
Sources: https://docs.livekit.io/agents/logic/turns/turn-detector.md (rendered 2026-11-21), https://huggingface.co/livekit/turn-detector (README, languages.json, LICENSE).

- **Vietnamese: not supported.** [VERIFIED-DOC] The 14 languages are English, Spanish, French, German, Italian, Portuguese, Dutch, Chinese, Japanese, Korean, Indonesian, Turkish, Russian, Hindi. The HF card lists the same 14 and says performance on unsupported languages is undefined. The `languages.json` file has no `vi`.
- In the plugin code `MultilingualModel.unlikely_threshold("vi")` returns None unless a remote lookup answers, so `supports_language` is false and the detector is skipped [VERIFIED-CODE, plugin 1.6.4]. In practice it does nothing for Vietnamese.
- Model: Qwen2.5-0.5B-Instruct fine-tuned and distilled from a 7B teacher, INT8 ONNX, CPU only, under 500 MB RAM. Context is the last 6 turns, truncated to 128 tokens. It predicts the probability of `<|im_end|>` after the user text. [VERIFIED-DOC]
- Input is **final text** from STT, with NFKC, lowercase and punctuation stripped. It needs no interim transcripts, so it would work with our non-streaming STT. It cannot hear prosody (the card says so). [VERIFIED-DOC]
- CPU latency: no official number found. [UNVERIFIED] NAMO's README quotes about 20-33 ms for it per sample [VENDOR]. The code has a 3 s timeout.
- Licence: LiveKit Model License. Free, but may only be used with LiveKit Agents (not standalone or other frameworks) and its outputs may not be used to train non-LiveKit models. [VERIFIED-DOC]
- The text detector is now **deprecated** and slated for removal in Agents 2.0. [VERIFIED-DOC]
- Combination with endpointing: low probability gives `max_delay`, otherwise `min_delay` (see section 0). With the old text detector the defaults are 0.5 s and 3.0 s.

### 1b. Multimodal audio detector (`inference.TurnDetector`, `v1` / `v1-mini`)
Sources: same turn-detector.md; https://livekit.com/blog/turn-detector-v1-1 (2026-11-20); https://github.com/livekit/eot-bench (Apache-2.0).

- Now the default and the recommended detector. [VERIFIED-DOC] `v1` is served from LiveKit Inference (free on LiveKit Cloud; self-hosted usage above a monthly allowance is billed per request). `v1-mini` runs locally on CPU, open weights, same LiveKit Model License, about 310-340 MB RAM per loaded copy.
- It listens to the user audio, and the full `v1` also reads the agent's last message. It does not need a transcript. [VERIFIED-DOC]
- **Languages: the same 14, no Vietnamese.** [VERIFIED-DOC] eot-bench also covers the same 14 languages.
- It exists in the 1.6.4 wheel (`voice/agent_session.py` line 366 defaults `turn_detection` to `inference.TurnDetector()`; `inference/eot/`). The docs now say 1.8.12 or later for the full feature set (the agent's last message and the turn length sent to `v1`). One search snippet of an older doc version said 1.6.1. [VERIFIED-CODE for presence; the 1.6.4 feature set is UNVERIFIED]
- **Vietnamese behaviour in `v1-mini`, from reading the code:** `ThresholdOptions.lookup` falls back to the English default (0.36) for unknown languages, and `supports()` returns True. So `v1-mini` would run for Vietnamese using an English threshold, and nothing says its accuracy was ever measured on Vietnamese. [VERIFIED-CODE for the fallback; accuracy UNVERIFIED]. It is worth testing, because it is almost free to try.
- Endpointing defaults with it: `min_delay` 0.3 s and `max_delay` 2.5 s (instead of 0.5 and 3.0). [VERIFIED-DOC] `min_delay` and `max_delay` can be overridden.
- Reported numbers [VENDOR, LiveKit's own eot-bench, English, at a 5% false-cutoff budget]: v1.1 waits about 810 ms and v1.1-mini about 1124 ms after true end of turn. At a 10% budget: 414 ms and 738 ms. Multilingual mean over 13 languages: v1.1 521 ms and v1.1-mini 715 ms at 5%.
- The CPU/mini model needs compute-optimised instances, not burstable ones, to avoid timeouts. [VERIFIED-DOC]
- A community report on 1.6.4 with Deepgram: `eou_delay` was always the full `max_delay` for one-word answers, and a LiveKit staff reply said short utterances are "notoriously difficult". Thread: https://community.livekit.io/t/high-response-latency-after-short-user-utterances-despite-preemptive-generation-and-aggressive-endpointing-agents-1-6-4/1658 (2026-07-15). This is a warning for any model-based hold.

### 1c. Endpointing options in 1.6.x
- `turn_handling=TurnHandlingOptions(turn_detection=..., endpointing={"mode": "fixed"|"dynamic", "min_delay", "max_delay", "alpha"}, interruption=..., preemptive_generation=..., user_turn_limit=...)` is present in 1.6.4. [VERIFIED-CODE `voice/turn.py`]
- `mode="dynamic"` (class `DynamicEndpointing` in `voice/endpointing.py`) keeps an exponential moving average (alpha 0.9) of between-utterance pauses and between-turn pauses, and moves the delay inside [min, max]. It learns from the session's own pauses, not from content. It would shrink the wait for fast talkers and give more wait to slow ones. It has no semantic understanding, so it is not a fix for thinking pauses, and with a fixed 1.5 s `min_delay` it only helps if `min_delay` is lowered. Python only per docs. [VERIFIED-DOC, VERIFIED-CODE]
- Preemptive generation (default on, LLM only; `preemptive_tts` optional; `max_speech_duration` 10 s, `max_retries` 3): the LLM starts on the transcript before the turn is confirmed, and the speculative response is discarded and regenerated if the transcript or context changes. [VERIFIED-DOC https://docs.livekit.io/agents/multimodality/audio.md] This addresses reply speed, not the false-end decision. Whether it applies to our setup depends on how the separate reply service is called from the LLM node. [UNVERIFIED for our code]
- `turn_detection="stt"` hands the decision to the STT provider (AssemblyAI, Deepgram Flux). Set `min_delay=0` in that mode, because `min_delay` is added after the provider's signal and `max_delay` has no effect. [VERIFIED-DOC, LiveKit blog 2026-06-30 https://livekit.com/blog/turn-detection-and-interruption-handling] This needs a **streaming** STT, so it does not fit Groq via StreamAdapter.
- Adaptive interruption handling (Python 1.5.0+, mode `adaptive`) separates real barge-in from backchannels while the agent talks. That concerns user interruptions of the agent, not the end of the user's turn. [VERIFIED-DOC]
- `user_turn_limit` caps how long a user may talk. Not relevant here.

## 2. Other end-of-turn models and services

### Pipecat Smart Turn v3.x (audio)
Sources: https://github.com/pipecat-ai/smart-turn (README), https://www.daily.co/blog/announcing-smart-turn-v3-with-cpu-inference-in-just-12ms/ (2025-09-11), https://www.daily.co/blog/improved-accuracy-in-smart-turn-v3-1/ (2025-12-03), https://huggingface.co/pipecat-ai/smart-turn-v3/raw/main/benchmarks/smart-turn-v3.2-cpu.md (generated 2026-01-07), https://docs.pipecat.ai/api-reference/server/utilities/turn-detection/smart-turn-overview.md.

- **Vietnamese listed among the 23 languages.** [VERIFIED-DOC] But in the project's own v3.2 CPU benchmark, **Vietnamese is the worst language**: accuracy 79.38% (1,004 samples; precision 0.811, recall 0.764; false positive rate 8.86%, false negative rate 11.75%), versus 92.63% overall and 94.26% English. A false positive here means "complete" when the user is not done, which is our exact failure. The test data are mostly TTS-synthetic (chirp3, orpheus, rime datasets) plus some human sets. [VERIFIED-DOC]
- Input: 16 kHz mono PCM, up to 8 s of the current turn, padded at the start. Whisper-Tiny encoder (8M parameters), ONNX int8 about 8 MB. Run it on the whole turn audio after VAD sees silence. [VERIFIED-DOC]
- Latency (blog, 2025-09): 12.6 ms on AWS c7a.2xlarge, 59.8 ms on c8g.medium, 94.8 ms on t3.medium (includes about 3 ms preprocessing). [VENDOR]
- Licence: BSD 2-clause, open data and training code. [VERIFIED-DOC]
- Plug-in to LiveKit: no existing LiveKit plugin found. [UNVERIFIED that none exists] It is audio-based, so it needs the user audio of the turn. A custom `_TurnDetector` would receive only `chat_ctx` (text), not audio, so we would have to buffer the VAD segments ourselves (for example from the audio frames) and run the ONNX model inside `predict_end_of_turn`. That is feasible but custom work. Pipecat itself waits `stop_secs` (default 3 s fallback) if the model says incomplete, and recommends VAD `stop_secs=0.2`.
- In eot-bench (English), SmartTurn v3.2 needs 1384 ms at a 5% false-cutoff budget, versus 810 ms for LiveKit v1.1 [VENDOR, LiveKit-run benchmark].

### NAMO Turn Detector v1 (VideoSDK), text
Sources: https://huggingface.co/videosdk-live/Namo-Turn-Detector-v1-Vietnamese and `-Multilingual` (model cards, created 2025-09), https://pypi.org/project/livekit-plugins-namo-turn-detector/ (versions 1.2.18-1.2.22, 2025-11-13 to 2025-12-15).

- **Vietnamese-specialist model:** DistilBERT multilingual-cased, about 135 MB quantised ONNX, below 13 ms. Accuracy 82.37%, F1 83.44%, precision 78.24%, recall 89.37% on "1000+ Vietnamese utterances" [VENDOR]. Apache-2.0.
- **Multilingual model:** mmBERT-base, about 295 MB, below 29 ms, 23 languages, average accuracy 90.25%. Vietnamese 86.45% (precision 0.8135, recall 0.9439, 1,004 samples) [VENDOR]. Apache-2.0.
- Input is text (STT transcript). Recall is higher than precision, so it leans toward calling turns complete. The test set and labelling method are not documented in the cards (looks synthetic or labelled by an LLM) [UNVERIFIED]. No independent evaluation found.
- Plug-in to LiveKit: the PyPI package `livekit-plugins-namo-turn-detector` (author "dangvansam", a third party, not LiveKit or VideoSDK as far as the metadata shows; Apache-2.0; requires `livekit-agents>=1.2.18`) provides `VietnameseModel`, `MultilingualModel`, and `predict_end_of_turn(chat_ctx)` and `unlikely_threshold(language)` methods (default threshold 0.7). Compatibility with 1.6.4 is UNVERIFIED. HF monthly downloads at fetch time: 28 for Vietnamese, 644 for multilingual, so little adoption.
- The README examples are cherry-picked (for instance it scores the fragment "Vay ở đâu" as complete at 0.99 for the Vietnamese model). Treat as anecdotal.
- A text model cannot see prosody, and Whisper-style transcripts drop fillers (see section 4), which is a weakness for thinking pauses.

### Deepgram Flux
- Streaming STT with built-in end-of-turn, model-based, under 400 ms decisions. `flux-general-multi` covers 10 languages: English, Spanish, French, German, Hindi, Russian, Portuguese, Japanese, Italian, Dutch. **No Vietnamese.** [VERIFIED-DOC https://deepgram.com/blog/introducing-flux-multilingual.md, 2026-04-29]. Ruled out.

### AssemblyAI streaming (Universal-3.6 Pro Realtime, `speech_model=universal-3-6-pro`)
Sources: https://www.assemblyai.com/docs/faq/language-support-for-real-time-transcription.md and https://www.assemblyai.com/docs/streaming/turn-detection.md (fetched 2026-11-21, undated).

- Vietnamese is in the 32-language streaming list. [VERIFIED-DOC] The older `universal-streaming-multilingual` has 6 languages without Vietnamese (from search snippets of older doc pages).
- End of turn is semantic: after `min_turn_silence` (128 ms in min_latency/balanced mode, 512 in max_accuracy) the model checks whether the transcript reads as complete. If not, the turn stays open until `max_turn_silence` (640 / 1280 / 2560 ms). It also holds turns that end in entities. [VERIFIED-DOC]
- Input: live audio over a WebSocket. It replaces Groq STT, so it is a different STT decision (STT quality for Vietnamese, price, privacy) and not just a turn detector. Whether the semantic check is as good for Vietnamese as for English is UNVERIFIED; the docs give no per-language endpointing numbers. Pricing not checked.
- LiveKit integration: `turn_detection="stt"` with `livekit-plugins-assemblyai`; set `min_delay` to 0. [VERIFIED-DOC LiveKit docs]
- In eot-bench English, AssemblyAI is at 1381 ms (5% budget), similar to Smart Turn. [VENDOR]

### OpenAI Realtime `semantic_vad`
- Semantic classifier on the words said, `eagerness` low/medium/high/auto. [VERIFIED-DOC https://developers.openai.com/api/docs/guides/realtime-vad.md] The max timeouts (8 s / 4 s / 2 s) come only from a third-party Java SDK reference [UNVERIFIED].
- It only exists inside the Realtime API (speech-to-speech), no stand-alone endpoint, and the docs give no language list. It would replace our pipeline, so not applicable.

### Krisp turn-taking (VIVA SDK)
- Audio-only model, CPU, "12+ languages" claimed on Product Hunt, no official list found. Needs a Krisp licence key (part of VIVA pricing); only the Pipecat wrapper is BSD. Vendor balanced accuracy 0.768 (v2, noisy audio). Sources: https://krisp.ai/blog/turn-taking-for-voice-ai/ (2025-08-05), https://docs.pipecat.ai/server/utilities/turn-detection/krisp-viva-turn, VIVA 2.0 press release 2026-05-06. Vietnamese support UNVERIFIED. Commercial and proprietary, so low fit.

### TEN Turn Detection (TEN-framework)
- English and Chinese only; Qwen2.5-7B based (7.6B parameters on HF), Apache-2.0. [VERIFIED https://huggingface.co/TEN-framework/TEN_Turn_Detection] Too heavy for CPU and no Vietnamese. Ruled out.

### VAP (Voice Activity Projection)
- Research model for turn-taking. The LREC-COLING 2024 paper trains one model on English, Mandarin and Japanese (https://arxiv.org/abs/2403.06487). No Vietnamese, no ready checkpoint. In eot-bench "VAP (silent agent)" is far behind (1724 ms at 5%). Not usable for us.

### Other models seen in eot-bench (English, LiveKit's table)
- p99lab turn-1, ultraVAD, Inworld SAVA, JoinIn AI Baton, Cartesia Ink 2, Gradium, Soniox. Language coverage and licences not checked; none checked for Vietnamese. [UNVERIFIED]

### Evaluating on our own Vietnamese data
- eot-bench is Apache-2.0 with adapter interfaces for custom local models and APIs, and its dataset format is simple: each pause of at least 100 ms labelled `eot` or `hold`. It could be reused as a harness with our own Vietnamese interview recordings, labelled by hand. (https://github.com/livekit/eot-bench) The English and 13-language datasets contain no Vietnamese. Whether the harness runs on an arbitrary language code is UNVERIFIED, though the README says adapters expose `supports_language(lang_code)`.

## 3. Practical techniques seen in the wild

All of these are vendor posts or docs, not studies, so the numbers are examples.

1. **Wait time depends on the transcript.** Telnyx (https://telnyx.com/release-notes/voice-ai-start-speaking-plan-release, 2025-10-16): `on_punctuation_seconds` 0.1 s after a sentence ending with punctuation, `on_no_punctuation_seconds` 1.5 s for mid-sentence, `on_number_seconds` 0.5-1.5 s for digits, baseline `wait_seconds` 0.3-1.5 s. Same idea in AssemblyAI's `min_turn_silence`/`max_turn_silence`. This is the cheapest way to meet the constraint: normal turns (complete sentence) use the short delay and unfinished ones use a long one.
2. **Provisional reply, cancel if the user continues.** Quiq (https://quiq.com/blog/why-we-stopped-treating-silence-as-the-end-of-a-turn/, updated 2026-08-05): on a pause start a reply on what was said; if the caller keeps talking, cancel it and run on the fuller utterance; a fast continuation classifier only triggers the cancel, so thresholds can be pushed well below pure VAD levels. LiveKit's preemptive generation is the same idea for the LLM step (LLM-only by default, retries up to 3, skipped beyond 10 s of speech). It reduces the cost of a wrong guess, but the user still hears a reply if the audio goes out before they continue, so it only helps when TTS is held until commit. The doc says so: TTS starts only after the turn is confirmed unless `preemptive_tts` is on.
3. **Semantic completeness from the STT/LLM side** instead of silence, as in AssemblyAI (entity-aware hold, p90 end-of-turn latency 0.83 s to 1.64 s on a phone-number benchmark [VENDOR], median unchanged).
4. **Filler and connective rules.** One open-source audio model labels audio incomplete when it ends on a filler or connective ("um", "er", "well", "and", "but", "because"); prosody research links held pitch and filled pauses to intent to continue. Source: search results, a paper on turn-holding fillers (https://arxiv.org/pdf/2305.02101) [not read in full].
5. **Per-question timing.** LiveKit lets us change endpointing at runtime with `update_options` ("shorter delays for a fast-paced quiz versus longer for a deliberate interview", from the docs). For an interview: longer `max_delay` after open-ended or technical questions, shorter after yes/no questions. Speechmatics gives the example of a question expecting a 6-digit ID. [VERIFIED-DOC for the LiveKit text; the Speechmatics example comes from a search summary]
6. **Backchannels and "xong rồi" signals.** Deepgram suggests matching a short token list (mhm, uh-huh) to separate backchannels from barge-in (https://deepgram.com/blog/backchannels-vs-interruptions-voice-agents). No source found with measured results for the agent producing a backchannel while waiting for a pause, nor for explicit "I am done" phrases; these are design options, not evidence-backed techniques. [UNVERIFIED benefit]
7. **Failure modes.** Raising only the silence threshold makes every reply slow. A model that keeps saying "incomplete" ends at the max timeout anyway and can still cut the user off (reported by a vendor post). Text-only models inherit STT errors and miss acoustic cues; audio-only models lack the words. Short answers ("vâng", "dạ") are the hardest for hold models (LiveKit staff comment above; LiveKit added a short-turns benchmark of 1,088 turns in v1.1).

## 4. Vietnamese specifics

Evidence is thin. Most items below are my linguistic background knowledge plus a few academic hits, and they should be checked on our own transcripts.

- **Hesitation fillers.** The only Vietnamese disfluency dataset found (Dao, Truong, Nguyen, WNUT 2022, https://aclanthology.org/2022.wnut-1.21) labels filled pauses ("interregnum") such as "ừm", "à", "ờ" and a self-correction "mà không" ("uh no"). Their data were synthetic disfluencies added to fluent text (5,871 utterances), so frequencies are not natural. A 2025 VNU study (https://jfs.ulis.vnu.edu.vn/index.php/fs/article/view/5428, 15 raters) found filler form affects perceived fluency more than position. No corpus study of positions or frequencies of "ừm/à/thì/là" found. [VERIFIED for existence; frequency data UNVERIFIED]
- **Additional hesitation words** commonly used while thinking (my knowledge, not from the sources): "ờ", "ừ", "ừm", "ơ", "à", "thì", "thì là", "kiểu như", "tức là", "ý là", "cái này", "cái đó", "như là", "nói chung", "để em nghĩ", "để mình nghĩ một chút", "chờ em một chút". The last three are explicit "I am thinking" announcements that a rule can treat as a hold.
- **Connectives that mark an unfinished turn** (my knowledge): "và", "với", "thì", "là", "mà", "nhưng", "nhưng mà", "vì", "vì vậy", "nên", "cho nên", "bởi vì", "tại vì", "hoặc", "hay", "còn", "rồi", "sau đó", "ví dụ", "chẳng hạn", "như", "của", "ở", "để", "khi", "nếu", "thì". Vietnamese has no inflection and the sentence can end on a classifier or preposition, so some of these (for example "rồi", "nữa", "thôi") can also end a complete sentence. A pure word-list rule needs testing on our data.
- **Completion markers.** Sentence-final particles ("ạ", "nhé", "nha", "nhỉ", "à", "hả", "chứ", "thôi", "đấy", "vậy") are in the "interactional domain" beyond the clause in linguistic analyses (https://etd.lib.nthu.edu.tw, a 2024 dissertation; Erlewine and Nguyen 2025 on polar-question particles; learner sources say "ạ" is polite and "nhé"/"nha" friendly). Pragmatically they mark the end of a speech act, so a transcript ending in "ạ", "nhé", "thôi", "vậy" is likely complete, but "ạ" mid-sentence after "dạ" (as in "dạ, ...") is an opener, not an ender. No source gives a measured rate. [mostly UNVERIFIED]
- **Short answers.** "Dạ", "vâng", "vâng ạ", "có", "không", "rồi ạ" are complete answers but are also openers for a longer answer ("Dạ, em nghĩ là ..."). In an interview, "dạ" alone followed by a pause is ambiguous. Best handled by the length of the previous question and answer so far.
- **Tones and prosody.** Vietnamese is tonal, so pitch carries lexical meaning and sentence-final pitch is a weaker end-of-turn cue than in English. A phonetics study says speaker attitude affects glottalisation on sentence-final particles (https://www.mdpi.com/2226-471X/10/9/238 per search summary, not read). Audio models trained mostly on English may mislearn pitch cues, consistent with Vietnamese being the worst language in Smart Turn v3.2 and with Mandarin/Chinese also scoring low there (85.79%). That is a hypothesis, not a finding. [UNVERIFIED]
- **ASR side effects (Whisper / Groq large-v3).** Whisper is trained to produce clean transcripts and drops most fillers, so "ừm", "ờ" will mostly not appear in text; a prompt containing fillers sometimes brings them back but can cause hallucinations (https://arxiv.org/pdf/2505.21551 [WhisperD], https://arxiv.org/pdf/2506.04076, OpenAI forum threads). A rule that waits on trailing "ừm" is therefore unreliable with our STT; trailing connectives and the absence of final punctuation are more dependable signals. Whether Groq's endpoint honours `prompt` for Vietnamese was not checked. [UNVERIFIED] Whisper also adds punctuation per segment, so the final character (".", "?", "," or none) is a usable signal, but its reliability on Vietnamese pauses was not measured.
- **Language code.** The detector picks a threshold from the language the STT reports. Check what Groq via StreamAdapter reports as `language` ("vi" vs "vietnamese" vs none), because a missing language disables the text detector (returns None) and falls to English defaults in the mini audio model. [VERIFIED-CODE for the lookup behaviour]

## 5. Comparison table

| Option | Input | Vietnamese | Added latency on a normal turn | Cost / licence | Fit for our pipeline (LiveKit 1.6.x, Groq non-streaming) |
|---|---|---|---|---|---|
| LiveKit text `MultilingualModel` | final text | No (14 languages, no `vi`; skipped in code) | none | LiveKit Model License, LiveKit-only, deprecated | Not usable |
| LiveKit audio `v1-mini` (local) | audio | Not listed. Code falls back to the English threshold, so it runs, accuracy unknown | none (min_delay 0.3 s default) plus about tens of ms, hidden in the wait | LiveKit Model License, free, 310-340 MB RAM/copy | Drop-in (it is the default in 1.6.4), but untested on Vietnamese; try it first, measure |
| LiveKit audio `v1` (cloud) | audio + agent text | Not listed | network call, 1 s timeout then fallback | free on Cloud; billed above allowance when self-hosted | Not listed for Vietnamese; needs cloud credentials |
| LiveKit `endpointing.mode="dynamic"` | pause statistics | language independent | none (within min/max) | free | Easy but no semantic signal; mild help only |
| Custom `_TurnDetector` with transcript rules (trailing connective, no end punctuation, fillers, thinking phrases) | final text | Yes, by our own lists | none (runs inside the min_delay wait) | free, our code | Best fit for the "no slower normal replies" constraint; precision must be measured on our data; private-API risk on upgrade |
| NAMO Vietnamese / Multilingual (via `livekit-plugins-namo-turn-detector` or our own ONNX call) | final text | Yes: 82.4% acc (vi-only), 86.5% acc / 0.94 recall (multi) [VENDOR] | about 13-29 ms [VENDOR], hidden in the wait | Apache-2.0; third-party plugin, low adoption; 135-295 MB | Plausible as the classifier inside a custom detector; accuracy numbers are not independent; leans to "complete" |
| Pipecat Smart Turn v3.2 (ONNX) | 16 kHz audio of the turn (up to 8 s) | Yes, but worst of 23 languages: 79.4% acc, FPR 8.9%, FNR 11.8% | about 12-95 ms by CPU, hidden in the wait | BSD-2, 8 MB | Needs custom audio buffering inside a custom detector; Vietnamese accuracy is weak on the vendor's own test; could be combined with text rules |
| AssemblyAI Universal-3.6 Pro streaming (`turn_detection="stt"`) | streaming audio (replaces Groq STT) | Yes (32 languages); EOT quality on Vietnamese not documented | median not worse by vendor claim; held turns wait up to `max_turn_silence` | paid API; a different STT and privacy decision | Strong semantic EOT but forces an STT change; not a small patch |
| Deepgram Flux multilingual | streaming audio | No | n/a | paid | Ruled out |
| OpenAI Realtime `semantic_vad` | audio (Realtime API) | Not documented | up to 2-8 s timeouts by eagerness [3rd-party ref.] | OpenAI Realtime pricing | Replaces whole pipeline; not applicable |
| Krisp VIVA turn model | audio | Unverified ("12+ languages") | ms-level [VENDOR] | proprietary key | Low fit |
| TEN Turn Detection | text (7.6B LLM) | No (en, zh) | GPU-class | Apache-2.0 | Ruled out |
| VAP | audio | No (en, zh, ja research) | n/a | research code | Ruled out |
| LLM-based continuation check (for example a small LLM asked "is the candidate finished?") | final text + last question | Yes in principle | 150-600 ms [UNVERIFIED estimate, not measured here], not hidden unless run inside the `min_delay` budget | per-call cost | Could run in parallel with the wait; no source measured it for Vietnamese |

## 6. Short assessment (my reading, not from a source)

- Built-in LiveKit models do not cover Vietnamese. The only built-in path that may run for Vietnamese is `v1-mini`, with an English threshold, and it is unmeasured.
- The 1.6.4 mechanism makes a custom detector cheap to add: it only needs to return a probability, and a low value stretches the wait from `min_delay` to `max_delay`. Normal turns are unaffected.
- A staged plan would be rules first (free, no latency), then NAMO Vietnamese or multilingual as the classifier, then Smart Turn audio if text alone is not enough. All of them need a small hand-labelled Vietnamese set of real interview pauses (labels `eot` vs `hold`) to compare, since every public Vietnamese number found is synthetic or vendor-reported.
- AssemblyAI streaming is the only off-the-shelf end-to-end option found with Vietnamese, but it changes the STT, so it should be judged as an STT migration.
