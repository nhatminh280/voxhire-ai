# Benchmarks

How each component's model was chosen. Every table has the data it was measured on underneath it.
Numbers are comparable only within one table (same test set, same code version, same run).
**CI** is a 95% confidence interval, bootstrapped over scenarios (or over speakers for proctoring).
Test data are hand-written scenarios, synthetic sessions or public datasets.

## Summary

Gemma 4 31B is in the top group on all five LLM tasks and is the cheapest model in that group, so the
whole system uses it. The two components that are not LLMs (speech recognition and speech synthesis) are
chosen separately.

| Component | Chosen | Compared | Deciding criterion | Headline number |
|---|---|---|---|---|
| Interview | gemma-4-31b-it (fallback minimax-m3) | 13 models | move match, then stability, speed, cost | 76% move match, 4.04 helpfulness (highest), 0% faulty lines, 0.6 s time to first token |
| Guard | gemma-4-31b-it + code rules | 5 models + rules | best F1 among models with false blocks at most 15% | F1 0.57, 11.1% false blocks |
| Planning (CV analysis) | gemma-4-31b-it | 7 models | drop fabricated quotes over 5%, then accuracy, speed, cost | accuracy 0.93, 91.2% [86.5, 95.1] on 31 pairs |
| Question suggestion | gemma-4-31b-it | 5 models | valid output at least 95%, then JD/CV fit, speed, cost | 100% valid, 96% JD/CV fit, $0.00028 per call |
| Inspector | gemma-4-31b-it | 10 → 5 → 2 models | finished grading at least 90%, foreign-script mix at most 10%, then quotes, drift, leading | 90.8% [85.6, 95.3] score-range hit vs 62.7% for an answer-length baseline |
| Speech-to-text | ElevenLabs Scribe v2 for AI sessions; Whisper (self-hosted) with Groq as fallback | 5 configurations | WER on an IT-terms set | Scribe v2 27.4% [25.6, 29.2] vs Groq large-v3 37.5% [35.2, 39.9] |
| Text-to-speech | VieNeu (dev), gTTS (server) | 2 engines | runs on a CPU-only server | first audio 0.13 s / 0.52 s |
| Phone detection | D-FINE-S | 2 models | catches more on OEP | 11 of 15 vs 5 of 15 |

## Interview

After each answer the AI picks a move (go deeper, clarify, challenge, and so on) and writes one short
question.

### Re-measured on the running prompt (v10, 17 Dec 2026)

Each cell is prompt v3 → prompt v10. Sorted by v10 helpfulness.

| Model | Move match (29 scenarios) | Helpfulness 1–5 | Faulty lines | Natural 1–5 | Rule-clean | TTFT p50 | USD / 1,000 turns |
|---|---|---|---|---|---|---|---|
| **gemma-4-31b-it** (chosen) | 61% → 76% (+15 [+2, +30]) | 3.89 → 4.04 | 9% → 0% | 4.07 → 4.36 | 90% → 100% | 0.9 → 0.6 s | 0.15 → 0.29 |
| qwen3.8-omni-flash | 59% → 75% (+16 [+5, +29]) | 3.44 → 3.66 | 20% → 9% | 3.91 → 4.38 | 88% → 99% | 2.1 → 0.6 s | 0.23 → 0.13 |
| gemini-3.1-flash-lite | 51% → 64% (+14 [-2, +31]) | 3.49 → 3.62 | 22% → 9% | 3.89 → 3.66 | 76% → 99% | 1.2 → 0.9 s | 0.42 → 0.68 |
| claude-haiku-5.5 | 59% → 61% (+2 [-13, +17]) | 3.50 → 3.57 | 43% → 24% | 3.26 → 3.74 | 64% → 83% | 1.8 → 1.1 s | 0.33 → 0.52 |
| qwen3.8-flash | 56% → 71% (+15 [0, +31]) | 3.27 → 3.47 | 20% → 16% | 4.13 → 4.49 | 88% → 100% | 1.2 → 0.7 s | 0.07 → 0.36 |
| minimax-m3 (fallback) | 55% → 66% (+10 [-3, +25]) | 3.70 → 3.40 | 16% → 13% | 4.09 → 4.07 | 97% → 98% | 0.8 → 0.6 s | 0.28 → 0.34 |
| gemma-4-26b-a4b-it | 53% → 75% (+22 [+6, +39]) | 3.17 → 3.34 | 17% → 13% | 3.92 → 3.98 | 90% → 100% | 1.2 → 0.6 s | 0.10 → 0.14 |
| qwen3.8-27b | 61% → 63% (+2 [-13, +17]) | 3.60 → 3.31 | 14% → 20% | 4.37 → 4.43 | 96% → 99% | 0.9 → 0.7 s | 0.17 → 0.26 |
| deepseek-v4-flash | 47% → 61% (+14 [0, +29]) | 3.55 → 3.25 | 18% → 23% | 4.16 → 4.35 | 96% → 98% | 1.8 → 0.8 s | 0.15 → 0.17 |
| qwen3-30b-a3b-instruct-2507 | 43% → 57% (+15 [+2, +29]) | 2.73 → 2.88 | 50% → 32% | 3.27 → 4.10 | 80% → 97% | 1.3 → 1.0 s | 0.14 → 0.23 |
| gpt-5-mini | 40% → 54% (+14 [-3, +32]) | 3.02 → 2.78 | 52% → 37% | 2.88 → 3.11 | 80% → 95% | 1.3 → 1.2 s | 0.28 → 0.24 |
| llama-4-maverick | 62% → 69% (+7 [-11, +24]) | 2.86 → 2.77 | 29% → 24% | 3.97 → 4.16 | 93% → 97% | 1.4 → 0.6 s | 0.10 → 0.45 |
| mistral-small-3.2-24b-instruct | 49% → 57% (+8 [-9, +26]) | 2.75 → 2.66 | 34% → 34% | 4.00 → 4.29 | 96% → 100% | 1.0 → 0.7 s | 0.12 → 0.20 |

Data: 13 models × 30 scenarios × 3 runs = 1,170 turns (29 scenarios count for move match); CI bootstrapped over
scenarios. Two Opus judges graded blind (κ = 0.82 for faulty lines) and a third judge settled disagreements.

### Model-selection round (prompt v3, 22 Oct 2026)

| # | Model | Match, should ∪ acceptable [95% CI] | Stable (of 29) | Rule-compliant | TTFT p50 / p90 | USD / 1,000 turns | Gemma minus this model (points) |
|---|---|---|---|---|---|---|---|
| 1 | llama-4-maverick | 62% [45, 78] | 15 | 90% | 1.4 / 1.8 s | 0.10 | −1.1 [−17, +15] |
| 2 | **gemma-4-31b-it** (chosen) | 61% [44, 78] | 17 | 77% | 0.9 / 1.5 s | 0.15 | — |
| 3 | qwen3.8-27b | 61% [44, 78] | 17 | 84% | 0.9 / 1.7 s | 0.17 | 0.0 [−17, +17] |
| 4 | claude-haiku-5.5 | 59% [41, 76] | 16 | 63% | 1.8 / 2.5 s | 0.33 | +2.3 [−15, +20] |
| 5 | qwen3.8-omni-flash | 59% | 13 | 76% | 2.1 / 3.9 s | 0.23 | +2.3 |
| 6 | qwen3.8-flash | 56% | 13 | 81% | 1.2 / 2.2 s | 0.07 | +4.6 |
| 7 | minimax-m3 (fallback) | 55% | 15 | 94% | 0.8 / 1.3 s | 0.28 | +5.7 |
| 8 | gemma-4-26b-a4b-it | 53% | 14 | 83% | 1.2 / 2.1 s | 0.10 | +8.0 |
| 9 | gemini-3.1-flash-lite | 51% | 13 | 74% | 1.2 / 1.5 s | 0.42 | +10.3 [+1, +21] |
| 10 | mistral-small-3.2-24b | 49% | 12 | 92% | 1.0 / 1.6 s | 0.12 | +11.5 |
| 11 | minimax-m2.5 (added) | 49% | 11 | 77% | 7.3 / 10.6 s | 0.88 | +11.5 |
| 12 | deepseek-v4-flash | 47% | 12 | 88% | 1.8 / 5.6 s | 0.15 | +13.8 |
| 13 | qwen3-30b-a3b-instruct-2507 | 43% | 11 | 76% | 1.3 / 2.2 s | 0.14 | +18.4 [0, +37] |
| 14 | gpt-5-mini | 40% | 11 | 70% | 1.3 / 1.7 s | 0.28 | +20.7 [0, +41] |

Data: 30 hand-written scenarios (29 usable) × 3 runs × 13 models, plus minimax-m2.5 added later. Selection order:
answer match, then stability, then speed, then cost. Two models within 5 points, or a CI of the difference
that contains 0, count as equal.

## Guard

A second LLM call that blocks a bad AI line before it is spoken. Rule: highest F1 among models whose
false-block rate on good lines is at most 15%.

| Model | Recall on bad lines | False block on good lines (≤ 15%) | Precision | F1 [95% CI] | Kappa | Error / timeout | p50 / p90 (s) | USD / 1,000 calls |
|---|---|---|---|---|---|---|---|---|
| rules only (code, no model) | 25.1% | 17.5% ✗ | 59.0% | 0.35 [0.29, 0.41] | 0.08 | – | – | 0 |
| **gemma-4-31b-it** (chosen) | 44.8% | 11.1% ✓ | 80.1% | 0.57 [0.52, 0.63] | 0.34 | 0.0% | 0.73 / 1.82 | 0.148 |
| minimax-m3 | 86.0% | 61.6% ✗ | 58.3% | 0.69 [0.66, 0.73] | 0.24 | 0.0% | 1.02 / 1.69 | 0.188 |
| gemini-3.1-flash-lite | 27.0% | 6.7% ✓ | 80.2% | 0.40 [0.34, 0.46] | 0.20 | 0.2% | 1.00 / 1.20 | 0.311 |
| claude-haiku-5.5 | 74.0% | 53.7% ✗ | 58.0% | 0.65 [0.61, 0.69] | 0.20 | 0.0% | 1.46 / 1.91 | 0.257 |
| qwen3-30b-a3b-instruct-2507 | 37.1% | 37.1% ✗ | 50.0% | 0.43 [0.37, 0.48] | 0.00 | 16.5% | 1.17 / 1.89 | 0.114 |

Data: 630 lines (315 bad + 315 good) drawn from 13 models × 30 scenarios. Labels from two blind LLM judges
(κ = 0.83), a third settled 73 lines. minimax-m3 and haiku have higher F1 but block over half of the good
lines, and every block costs a regeneration.

The whole chain (code rules + Guard):

| Measure | Value |
|---|---|
| Bad lines blocked before reaching the candidate | 57.5% [47.6, 68.9] |
| Bad lines reaching the candidate per 100 lines (when the AI is bad 10% of the time) | 10.0 → 4.3 [3.1, 5.2] |
| Good lines blocked by mistake (the price) | 27.0% [18.6, 35.8] |

## Planning: CV analysis

Reads the CV and JD and extracts skills, experience and quotes as evidence. Rule: drop models whose
fabricated-quote rate is over 5%, then accuracy, speed, cost.

### 7 models on 8 CV/JD pairs (round 3, 2 Dec 2026)

| Model | Accuracy | Fabricated quotes (≤ 5%) | Wrongly accepted with evidence | p50 | p90 | Errors | Cost / session |
|---|---|---|---|---|---|---|---|
| claude-sonnet-5.5 (low thinking) | 0.93 | 4.1% ✓ | 0 | 4.2 s | 5.1 s | 0 | ~$0.0096 |
| **gemma-4-31b-it** (chosen) | 0.93 | 4.1% ✓ | 0 | 2.0 s | 6.2 s | 0 | ~$0.0002 |
| claude-haiku-5.5 | 0.83 | 1.0% ✓ | 0 | 3.2 s | 4.0 s | 0 | ~$0.0005 |
| gemini-3.1-flash-lite | 0.77 | 0.0% ✓ | 2 | 1.5 s | 1.9 s | 0 | ~$0.0006 |
| gemini-3.8-flash (low thinking) | 0.67 | 4.3% ✓ | 0 | 3.5 s | 4.5 s | 0 | ~$0.0017 |
| qwen3-30b-a3b-instruct-2507 | 0.63 | 16.3% ✗ | 8 | 7.8 s | 8.8 s | 0 | ~$0.0002 |
| minimax-m3 | 0.47 | 9.2% ✗ | 0 | 2.1 s | 3.0 s | 0 | ~$0.0006 |

Data: 8 CV/JD pairs × 2 runs, answers written before the run, graded by code. Sonnet ties gemma on accuracy
but costs about 50 times more per session.

### Larger sample and a no-LLM baseline

| Measure | Gemma | Baseline | Difference |
|---|---|---|---|
| Accuracy, 31 pairs × 2 runs | 91.2% [86.5, 95.1] (385/422) | 78.9% [70.6, 86.2] (string match + alias table, no LLM) | +12.3 points [4.2, 21.5] (paired) |
| Fabricated quotes | 3.1% [0.7, 6.2] (9/287) | — | — |

## Question suggestion

Drafts 3 technical and 2 behavioral questions from the CV and JD. Rule: valid output at least 95%, then
JD/CV fit, then speed, then cost.

| Model | Valid (≥ 95%) | JD/CV fit | Right language | p50 / p90 (s) | Cost / call |
|---|---|---|---|---|---|
| **gemma-4-31b-it** (chosen) | 100% (16/16) ✓ | 96% (46/48) | 100% | 2.9 / 4.5 | $0.00028 |
| minimax-m3 | 100% (16/16) ✓ | 96% (46/48) | 100% | 4.3 / 7.4 | $0.00065 |
| gemini-3.1-flash-lite | 100% (16/16) ✓ | 94% (45/48) | 100% | 2.2 / 2.4 | $0.00097 |
| claude-haiku-5.5 | 88% (14/16) ✗ | 96% (46/48) | 100% | 4.7 / 4.9 | $0.00055 |
| qwen3-30b-a3b-instruct-2507 | 94% (15/16) ✗ | 84% (38/45) | 100% | 8.7 / 17.1 | $0.00024 |

Data: 8 CV/JD pairs × 2 runs × 5 models = 80 runs; every number is computed by code, no model grades.
Gemma, minimax-m3 and flash-lite pass the gate; gemma is kept because it is the cheapest of the three and fits the
JD/CV as well as minimax-m3.

Re-measured on 31 pairs × 2 runs with gemma only: 100% valid (62/62), 96.7% [93.2, 100] JD/CV fit, 0 duplicate
questions in 310.

## Inspector

Reads the transcript, scores each answer, rolls scores into columns and writes the notes for HR.

### Selection round: 5 models, one code version (17 Nov 2026)

Rules written before the run: finished grading under 90%, or foreign-script mix over 10%, is dropped.

| Model | Finished (≥ 90%) | Range hit (reference) | Range hit with matching quotes (ranking) | Correct quotes | Foreign-script mix (≤ 10%) | Drift on regrade | Leading Δ | USD / run | p50 / p95 (s) |
|---|---|---|---|---|---|---|---|---|---|
| **gemma-4-31b-it** (chosen) | 100% | 64% | 48% | 72% | 0% ✓ | 0.09 | +0.00 | 0.0029 | 19.8 / 28.4 |
| qwen3-30b-a3b-instruct-2507 | 100% | 75% | 51% | 74% | 8% ✓ | 0.22 | −0.03 | 0.0058 | 31.8 / 51.0 |
| deepseek-v4.1-flash | 100% | 93% | 43% | 43% | 0% ✓ | 0.20 | −0.02 | 0.0027 | 18.8 / 28.1 |
| nvidia/nemotron-3-super-120b-a12b (dropped) | 100% | 91% | 81% | 82% | 92% ✗ | 0.08 | −0.35 | 0.0075 | 15.9 / 52.3 |
| qwen3.6-35b-a3b (dropped) | 88% ✗ | 92% | 67% | 62% | 5% ✓ | 0.10 | +0.08 | 0.0061 | 47.4 / 114.4 |

Data: 8 synthetic sessions with score ranges written in advance × 3 runs = 24 runs per model. The sessions were
written by an LLM and used to drop models, not to rank quality. Nemotron led several columns but 92% of its runs
mixed in text from another script.

### Current Inspector (v16), larger sample

| Option | Score-range hit [95% CI] | Absolute error |
|---|---|---|
| **Inspector v16 (gemma)** | 90.8% [85.6, 95.3] | 0.33 [0.28, 0.39] |
| Always give 2.0 | 44.6% [29.9, 59.7] | — |
| Always give 3.0 | 35.6% [22.0, 49.4] | — |
| Based on answer length only | 62.7% [48.9, 76.4] | — |

Data: 53 synthetic sessions (45 independent) × 3 runs. Absolute error of the three baselines: 0.77 to 1.35.
Difference to the answer-length baseline: +28.1 points [14.0, 42.2]. Finished on the first call 96.3%
[92.6, 99.3]; with the regrade for missing columns, all columns present went 94.8% → 99.3%.

## Speech-to-text

Not an LLM, so compared by WER (word error rate, lower is better). Production order: ElevenLabs Scribe v2 for
Vietnamese AI sessions when configured; self-hosted Whisper (faster-whisper) as the main fallback, with Groq behind it.

### IT-terms set (vi-asr-tech-test, 508 utterances, 23 Dec 2026)

Same set, same scoring, no vocabulary prompt. Term accuracy is the share of English technical terms recognized
correctly.

| Configuration | WER [95% CI] | CER | Term accuracy |
|---|---|---|---|
| **elevenlabs-scribe-v2** | 27.4% [25.6, 29.2] | 17.4% | 70.9% |
| groq whisper-large-v3 | 37.5% [35.2, 39.9] | 26.7% | 63.2% |
| faster-whisper large-v3 (self-hosted, T4 GPU) | 38.2% [35.6, 40.8] | 26.7% | 59.6% |
| groq whisper-large-v3-turbo | 40.1% [37.8, 42.5] | 27.8% | 55.3% |
| PhoWhisper-large (self-hosted, T4 GPU) | 43.9% [41.9, 45.9] | 27.4% | 33.4% |

Data: 508 utterances (30 minutes), no failed runs in any configuration. ElevenLabs batch API at $0.20 per audio
hour. The CIs of Scribe v2 and Groq large-v3 do not overlap.

### Standard Vietnamese (FLEURS vi_vn, 300 utterances)

| Configuration | WER [95% CI] | CER |
|---|---|---|
| Groq whisper-large-v3-turbo | 9.8% [8.7, 11.0] | 5.3% |
| Groq whisper-large-v3 | 8.3% [7.5, 9.2] | 4.3% |
| PhoWhisper-large | 8.1% [6.9, 9.2] | 5.5% |
| faster-whisper large-v3 | 8.3% [7.5, 9.2] | 4.3% |
| ElevenLabs Scribe v2 | not run | not run |

### ASR correction after speech-to-text (layers 1 and 2 on, layer 3 off)

| Set | Term accuracy before → after | Difference [95% CI] | WER |
|---|---|---|---|
| Real voice, 50 utterances (one speaker) | 50.8% → 83.3% | +32.6 points [+24.4, +40.9] | 16.4% → 13.1% |
| Tech-test, 63 utterances | 65.5% → 77.3% | +11.8 points [+4.8, +20.0] | 40.7% → 41.0% |

Data: paired bootstrap over utterances.

## Text-to-speech, latency and cost

### Two Vietnamese TTS engines

| Measure | VieNeu | gTTS (server) |
|---|---|---|
| Time to first audio, p50 (p90) | 0.13 s (0.16) | 0.52 s (0.93) |
| CER when re-transcribed by Whisper | 2.4% | 1.2% (difference +1.2 [+0.3, +2.3]) |
| Terms heard correctly | 79% | 91% |
| 3 sessions speaking at once, p90 | 1.67 s | 1.21 s |

Data: 24 Vietnamese sentences × 3 runs per engine, 72 pairs for the CER comparison. VieNeu runs on a developer
machine; gTTS runs on the CPU-only server.

### Time the candidate waits for the AI

| Setup | Wait |
|---|---|
| Developer machine | ≈ 3.5 s (3.53 s) |
| Server | ≈ 3.9 s (3.91 s) |
| Pinning one provider vs default | +0.58 s [+0.26, +0.91], so pinning was removed |

Sum of per-stage medians; the default LLM stage is 1.78 s [1.65, 1.88], 30 turns × 4 nights.

### Cost of a 30-minute session

| Part | Cost |
|---|---|
| Whole session | $0.05 to $0.28 (0.0480 to 0.2789) |
| LLM during the session | $0.025 to $0.040 |
| TTS (gTTS) | $0 |

Data: 13 trial sessions with a human speaker (213 turns, 93.8 minutes), scaled to 30 minutes.

## Proctoring

Two tiers: the browser detects looking away and extra faces during the session; afterwards the server
re-checks the video for phones and drops false alarms.

### Phone detection

| Model | OEP: interval of category 5 caught | Angled view | Time per frame | Status |
|---|---|---|---|---|
| **D-FINE-S** | 11 of 15 | 4 of 6 | 196 ms | running on the GPU server (threshold 0.5, 2 of 3 frames) |
| EfficientDet-Lite2 | 5 of 15 | 1 of 6 | 99 ms | replaced by D-FINE-S |

Data: small counts (OEP category 5: 15 intervals; angled view: 6), so no CI.

### Whole-system options (OEP: 24 people, 628,476 frames, 564 labelled cheating intervals)

| Option | Precision | Recall | F1 | False alarms / 10 min |
|---|---|---|---|---|
| Earlier thresholds | 0.484 | 0.417 | 0.448 | 7.28 |
| **Option A: browser + server** (in use) | 0.562 | 0.722 | 0.632 | 8.64 |

407 of 564 intervals hit; chance level is 313 (p = 0.005).

### Browser look-away thresholds (unseen people)

| Thresholds | F1 | Above chance |
|---|---|---|
| 12°/22°, 4 s, eyes 0.25 | 0.605 (recall 0.571) | +75 intervals |
| Earlier 28°/22°, 5 s | 0.267 | +6 intervals |

Data: 4-fold cross-validation split by person, 1,764 configurations. Whole system on unseen people: 0.702
[0.613, 0.804] of cheating intervals hit, +88.5 [53.0, 129.0] intervals above chance, 26.6 [17.2, 37.5] raw
markers per 30 honest minutes that are false alarms (bootstrap over people).
