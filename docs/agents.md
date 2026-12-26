# Agents

Each section says what the agent does, how it runs and which model it uses. Numbers behind the model
choices are in [benchmarks.md](benchmarks.md). The LLM for every agent defaults to `gemma-4-31b-it`
through OpenRouter, and each agent's model can be overridden with an environment variable.

| Agent | Job | Model |
|---|---|---|
| [Interview](#interview) | Leads the live voice interview | gemma-4-31b-it (fallback minimax-m3) |
| [Guard](#guard) | Blocks bad questions before they are spoken | gemma-4-31b-it + code rules |
| [CV analysis (Planning)](#cv-analysis-planning) | Reads CV and JD into a grounded plan | gemma-4-31b-it |
| [Question suggestion](#question-suggestion) | Drafts 5 interview questions for HR | gemma-4-31b-it |
| [Inspector](#inspector) | Scores a finished session | gemma-4-31b-it |
| [Speech recognition](#speech-recognition-and-asr-correction) | Turns the candidate's voice into text | Whisper / ElevenLabs Scribe v2 |
| [Proctoring](#proctoring) | Flags look-aways, extra faces and phones | MediaPipe in the browser, D-FINE-S on the server |

## Interview

Leads the Phase 2 screening by voice. After each answer it picks a **move** (go deeper, clarify,
challenge, move on, close, and so on) and writes one short question. Which move is allowed is decided by code
(`policy.decide`), so the LLM cannot skip questions or run past the time budget. The full decision flow is in
[architecture.md](architecture.md#how-the-ai-chooses-what-to-say).

- **Code**: `ai-services/app/agents/interview/`, `ai-services/app/orchestrator/`.
- **Silence handling**: after 30 s of silence the AI nudges, then checks the microphone or asks whether to
  move on, then moves to the next main question.
- **Never rejects**: the AI cannot cancel or fail a candidate; HR decides.
- **Fallbacks**: three generation attempts (the third on a fallback model from another provider), then a safe
  scripted line. Three failed turns in a row mark the interviewer unavailable.

## Guard

A second LLM call that blocks a bad AI question before it is spoken. It checks the draft against a taxonomy of ten
failure types (F1 to F10). Hard rules written in code run first and cost nothing; the LLM check runs only when they pass.

```mermaid
flowchart TD
  a0["next turn"] --> a1{"policy result"}
  a1 -- "Silent or Scripted" --> a2["spoken as is, no Guard"]
  a1 -- "Generate" --> a3["draft question"]
  a3 --> a4{"draft in budget?"}
  a4 -- "no" --> a5["safe line"]
  a4 -- "yes" --> a6{"hint request or next-question move?"}
  a6 -- "yes" --> a7["fixed refusal or scripted question, no Guard"]
  a6 -- "no" --> a10["hard rules, then Guard LLM"]
  a10 --> a11{"ok?"}
  a11 -- "ok" --> a13["speak"]
  a11 -- "blocked" --> a15{"already regenerated?"}
  a15 -- "no" --> a16["add the reason, generate again"]
  a16 --> a10
  a15 -- "yes" --> a5
```

If the Guard call times out or returns malformed JSON it fails open, so a Guard outage never stalls an
interview. Measured trade-offs are in [benchmarks.md](benchmarks.md#guard).

## CV analysis (Planning)

Reads the CV against the job description and extracts skills, experience and **quotes from the CV as evidence**.
Every quote is checked against the CV text (whole words, in order); a skill whose quote is not in the CV is dropped. The result is a plan
contract the interview uses to choose main questions.

```mermaid
sequenceDiagram
  participant BE as Backend
  participant ST as Session store
  participant AC as CV analysis
  participant LM as LLM
  BE->>ST: create session with CV, JD, level
  ST-->>BE: created (returns at once)
  ST->>AC: analyze in the background
  AC->>LM: CV and JD, each cut to 12000 characters
  LM-->>AC: skills, experience, quotes
  AC->>AC: verify each quote appears in the CV
  AC-->>ST: plan
  ST->>ST: cv_plan_ready, attach the plan to the session
```

The session is created without waiting for the analysis; the plan is attached when it is ready.

## Question suggestion

The "AI suggest" button for HR. From the CV and JD it drafts **3 technical and 2 behavioral** questions. HR edits
and approves them; nothing is added without HR.

```mermaid
flowchart LR
  HR["HR clicks suggest"] --> BE["backend checks the phase and content lock"]
  BE --> BR["ai-services bridge<br/>422 if JD and CV are both empty"]
  BR --> CV["CV analysis, if a CV exists"]
  CV --> PROMPT["skills marked verified, gap, core"]
  PROMPT --> LM["LLM, temperature 0.4,<br/>schema: exactly 5 questions"]
  LM --> CLEAN["drop empty and duplicate,<br/>trim length, default competency"]
  CLEAN --> OUT["questions returned to HR,<br/>must_ask = false"]
```

## Inspector

Reads the transcript and evidence after a session, scores each answer against the plan's criteria, rolls the
scores up into columns and writes the notes HR sees.

```mermaid
flowchart TD
  a["evaluate session"] --> b["one LLM call: session sheet"]
  b -- "rate limited" --> e1["queue waits 30 s"]
  b -- "auth or credit error" --> e2["queue waits 300 s"]
  b -- "bad JSON, truncated, timeout" --> e3["retry after 30 s, 2 min, 8 min"]
  b --> c["build contract:<br/>verify quotes, compute columns and total"]
  c --> d{"required columns missing?"}
  d -- "no" --> out["evaluation contract"]
  d -- "yes" --> t{"time left to regrade?"}
  t -- "no" --> out
  t -- "yes" --> r["regrade once"]
  r --> cmp{"fewer missing columns?"}
  cmp -- "yes" --> better["keep the new answer"]
  cmp -- "no" --> keep["keep the first answer"]
  better --> out
  keep --> out
```

Grading runs in a queue with a lease, so a crashed worker never loses a session. The Inspector never sees the
candidate's name, email or phone. HR can request a rescore, and a pass threshold (default 3.0) is HR's choice.

## Speech recognition and ASR correction

Vietnamese interviews mix English technical terms into Vietnamese speech, which general models mishear. Two
measures help:

1. **Whole-turn re-transcription** in the background with a vocabulary prompt built from the JD, CV and plan.
2. **Domain-term correction** in code, with no LLM:

```mermaid
flowchart TD
  src["JD, CV, plan, questions"] --> bv["build vocabulary<br/>up to 60 terms"]
  bv --> bp["Whisper prompt in natural sentences"]
  subgraph L1["Layer 1: re-listen with vocabulary"]
    wt["whole-turn transcription"]
    gd{"guard: echo, too short, too long"}
  end
  bp --> wt
  wt --> gd
  gd -- "bad" --> fb["use the segment text"]
  gd -- "ok" --> raw["raw whole-turn text"]
  subgraph L2["Layer 2: phonetic match, no LLM"]
    mt["match against vocabulary"]
  end
  raw --> mt
  bv --> mt
  mt -- "score 0.85 or more, not a Vietnamese word" --> rep["replace with the term"]
  mt -- "0.60 to 0.85" --> sus["record as suspect"]
  mt -- "below 0.60" --> keep["keep"]
  rep --> out["corrected text"]
  sus --> out
  keep --> out
```

The configuration also supports an optional third layer (an LLM that fixes suspects, with a check that it did
not change the meaning); it is off by default. Speech-to-text provider order is set by environment: ElevenLabs
Scribe v2 first for Vietnamese AI sessions when configured, with Whisper (self-hosted or Groq) as fallback.

## Proctoring

Two tiers. The browser watches live and only **records events**; the candidate sees no warning. After the
session the server re-checks the recording.

```mermaid
flowchart TD
  f0["every 250 ms: face landmarks"] --> h["head away<br/>no face, or yaw over 12 deg,<br/>or pitch over 22 deg from baseline"]
  f0 --> e["eyes away<br/>gaze offset over 0.25 from baseline"]
  h --> away["away = head OR eyes"]
  e --> away
  away -- "not away for 1 s" --> endm["end the gaze event"]
  away -- "away continuously 4 s" --> open["open a gaze event"]
  open -- "no face" --> r1["reason: no_face, counted"]
  open -- "head turned" --> r2["reason: head_turned, counted"]
  open -- "head in range, only eyes" --> r3["reason: eyes, listed only"]
  r3 -- "later head turn or face lost" --> up["upgraded to counted"]
```

- **Eyes-only look-aways are listed for HR but never counted**, because eye tracking from a webcam is noisier
  than head pose.
- **Server re-check** (`ai-services/app/proctor`): analyzes the recorded video parts and browser events for
  extra faces, phones (D-FINE-S) and other signals, then assesses a risk level. It never changes a score.
- **HR confirms or dismisses** each signal; only confirmed ones count as "cheated before".
- Recordings link each event to the exact second (event time minus 5 s, transcript time minus 2 s).
