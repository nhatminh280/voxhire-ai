# Architecture

Diagrams are written in [Mermaid](https://mermaid.js.org/) and render directly on GitHub.

## System overview

```mermaid
flowchart LR
  HR([HR]) --> FE
  CAND([Candidate]) --> FE
  INT([Interviewer]) --> FE
  FE["frontend<br/>React + Vite"] -- "REST + SSE" --> BE["backend<br/>FastAPI"]
  FE -- "WebRTC" --> LK["LiveKit"]
  BE --> PG[("Postgres")]
  BE --> MEDIA[("media: recordings,<br/>frames")]
  BE -- "HTTP bridge" --> AIS["ai-services<br/>planning, inspector,<br/>suggestions, proctoring"]
  BE -- "events + webhooks" --> ORCH["orchestrator<br/>session state machine"]
  LK <--> AGENT["interview agent<br/>voice worker"]
  AGENT -- "candidate_spoke" --> ORCH
  ORCH -- "say" --> AGENT
  ORCH --> LLM["LLM provider"]
  AIS --> LLM
  AGENT --> STT["speech-to-text"]
  AGENT --> TTS["text-to-speech"]
```

| Part | Responsibility |
|---|---|
| **frontend** | HR dashboard, candidate rooms, interviewer room; in-browser gaze checks (MediaPipe). |
| **backend** | Cases, phases, scheduling, mail, reports, recordings; the only caller of the AI layer. |
| **orchestrator** | Owns the state of every AI-led interview session; decides what the AI says next. |
| **interview agent** | LiveKit worker: listens (VAD + STT), speaks (TTS), forwards turns to the orchestrator. |
| **ai-services** | Stateless agents: CV analysis, question suggestion, post-session evaluation, proctoring. |

## The three-phase pipeline

```mermaid
flowchart LR
  A["Case<br/>CV + JD + HR requests"] --> P1["P1 Online assessment<br/>quiz + coding, proctored"]
  P1 -- "HR gate" --> P2["P2 Screening<br/>AI-led or human-led,<br/>recorded, proctored"]
  P2 -- "HR gate" --> P3["P3 Panel interview<br/>up to 4 interviewers,<br/>Q&A and coding stations"]
  P3 --> R["Final report"]
  R --> O["Outcome mail"]
  P1 -.-> S["integrity signals"]
  P2 -.-> S
  P3 -.-> S
  S --> HRR["HR review:<br/>confirm or dismiss"]
```

HR evaluates each phase and passes or skips it. The AI evaluation and the AI vision detectors can be
switched on or off per phase. In an AI-led screening the AI is the interviewer, but it never rejects
anyone: HR decides.

## From voice to orchestrator

```mermaid
flowchart TD
  C(["Candidate speaks"]) --> LK["LiveKit audio"]
  LK --> VAD["Silero VAD<br/>cuts speech into segments"]
  VAD --> STT["Speech-to-text<br/>per segment"]
  STT --> HF{"hallucination filter"}
  HF -- "invented text" --> DROP["dropped"]
  HF -- "ok" --> FIX["ASR fixer<br/>domain-term correction"]
  FIX --> HOLD["held final transcripts"]
  VAD -. "background" .-> WT["whole-turn re-transcription<br/>with a vocabulary prompt"]
  WT -. "used only if it matches the turn" .-> HOLD
  HOLD --> END{"turn complete?<br/>1.5 s of silence"}
  END --> DRV["orchestrator driver<br/>merges fragments, waits for bootstrap"]
  DRV --> EV["POST /sessions/id/events<br/>candidate_spoke"]
  EV --> ORCH["Orchestrator"]
  ORCH -- "actions: say" --> TTS["text-to-speech"]
  TTS --> LK
```

A separate background path re-transcribes each turn with a speech-to-text batch API for the report only
(it never changes what the AI hears during the interview).

## One candidate turn

```mermaid
sequenceDiagram
  autonumber
  participant C as Candidate
  participant VA as Voice agent
  participant OR as Orchestrator
  participant JR as Job runner
  participant LI as Interview logic
  participant LM as LLM
  C->>VA: finishes speaking, 1.5 s silence
  VA->>OR: POST candidate_spoke
  OR->>OR: lock session, check event id, transition
  OR->>JR: slow job: agent turn
  Note over OR,VA: lock released, worker waits up to ORCH_REPLY_WAIT_S
  JR->>LI: next turn
  LI->>LI: policy decides: silent, scripted or generate
  alt scripted
    LI-->>JR: pre-written line, no LLM
  else generate
    LI->>LM: pick a move and write one question
    LM-->>LI: move + question
    LI->>LM: hard rules, then Guard
    LM-->>LI: ok or blocked
    Note over LI,LM: blocked: regenerate once, then a safe fallback
    LI-->>JR: reply
  end
  JR->>OR: agent_turn event
  OR-->>VA: actions: say
  VA->>C: text-to-speech audio
  VA->>OR: agent_spoke
```

Every request carries a contract-version header and a service key, and each caller may only send the
event types it owns. Events are idempotent by `event_id`, and every transition writes a Postgres checkpoint.

## Session lifecycle

```mermaid
stateDiagram-v2
  direction TB
  state "In session<br/>quiz, Q&A, coding, closing" as in_parts
  [*] --> scheduled
  scheduled --> precheck: candidate joined
  scheduled --> awaiting_hr: no show
  precheck --> in_parts: precheck passed
  precheck --> awaiting_hr: over 15 min
  in_parts --> disconnected: candidate left
  disconnected --> in_parts: rejoined
  disconnected --> awaiting_hr: over 5 min
  in_parts --> awaiting_hr: worker lost
  in_parts --> evaluating: last part done
  in_parts --> failed: agent failed
  awaiting_hr --> evaluating: score partial
  awaiting_hr --> disconnected: continue
  awaiting_hr --> canceled: HR cancels
  evaluating --> completed: evaluation done
  evaluating --> failed: evaluation failed
  failed --> evaluating: rescore
  completed --> [*]
  canceled --> [*]
```

## How the AI chooses what to say

The decision is a pure function of the session state; the LLM only writes the sentence for one chosen move.

```mermaid
flowchart TD
  T["trigger: start, answer, silence"] --> D["policy.decide<br/>pure code"]
  D -- "Silent" --> S0["say nothing"]
  D -- "Scripted" --> S1["HR-written or fixed line<br/>no LLM call"]
  D -- "Generate, with a menu of moves" --> G1["generate, attempt 1"]
  G1 -- "error or slow" --> G2["attempt 2"]
  G2 -- "error" --> G3["attempt 3, fallback model"]
  G3 -- "still failing" --> SF["safe line:<br/>next main question, re-ask,<br/>fixed line or silence"]
  G1 -- "valid JSON" --> R["hard rules in code"]
  G2 -- "valid JSON" --> R
  G3 -- "valid JSON" --> R
  R -- "violation" --> RG["regenerate once<br/>with the reason"]
  R -- "ok" --> GU["Guard LLM check"]
  GU -- "ok" --> OK["speak the sentence"]
  GU -- "blocked" --> RG
  RG --> R2["rules + Guard again"]
  R2 -- "ok" --> OK
  R2 -- "blocked" --> SF
```

Typical routing inside a Q&A answer: unclear or filler-only audio gets a "could you repeat" line;
"I have not used X" and "I don't know" move on to the next main question; requests to skip or for hints get a
fixed polite refusal; everything else goes to `Generate`, where the LLM picks one of 11 moves
(go deeper, clarify, challenge, and so on). After 30 seconds of silence the AI nudges, then checks the
microphone or asks whether to move on, then moves to the next question.
