# VoxHire

VoxHire is a hiring pipeline that screens candidates with a **voice interview run by an AI**,
checks coding skills, watches for cheating, and gives HR an evidence-backed report to decide on.

This repository holds the application code: the AI services, the web backend and the web frontend.

```
 HR ──┐        candidate (phase link)        interviewer (invite link)
      ▼                  ▼                           ▼
  ┌──────────────────── frontend (React) ─────────────────────────┐
  │ HR dashboard · candidate rooms · interviewer room             │
  └───────────────┬───────────────────────────────┬───────────────┘
                  │ REST + SSE                    │ WebRTC (LiveKit)
                  ▼                               ▼
          backend (FastAPI) ── HTTP ──▶  ai-services ◀── voice agent
          cases · phases · mail          orchestrator · planning · inspector
          reports · recordings           guard · proctoring · STT / TTS
                  │
               Postgres
```

## The pipeline

```
Case ─ P1 Online assessment ─▶ P2 Screening ─▶ P3 Panel interview ─▶ Final report ─▶ Outcome
        quiz + coding             AI-led or human-led   up to 4 interviewers
        proctored                 recorded, proctored   Q&A and coding stations
```

- **P1 – Online assessment**: quiz and coding tasks in Python, JavaScript, Java and C++, graded automatically.
- **P2 – Screening**: a Vietnamese or English voice interview, led by the AI or by a human.
  The AI never rejects a candidate; HR always makes the decision.
- **P3 – Panel interview**: human interviewers with a shared workspace (editor, whiteboard).
- **Integrity signals** (look-aways, phones, second voices) are listed for HR to confirm or dismiss.
  Recordings are linked to the exact moment of each event and transcript line.
- **Per-phase AI assistance** can be switched on or off by HR.

## What is in this repository

| Folder | What it is |
|---|---|
| [`ai-services/`](ai-services) | Python AI layer: the interview **orchestrator** and **voice agent**, plus the CV-analysis and question-suggestion (Planning), Inspector (evaluation), Guard and ranking agents, and the proctoring models. |
| [`backend/`](backend) | FastAPI service for cases, phases, scheduling, mail, reports, media and the bridge to the AI layer. |
| [`frontend/`](frontend) | React + Vite app for HR, candidates and interviewers (Monaco editor, whiteboard, LiveKit rooms, MediaPipe in the browser). |

### AI services in more detail

- **Voice interview**: LiveKit audio → voice activity detection → speech-to-text → Vietnamese ASR correction →
  orchestrator → text-to-speech. Details in [`ai-services/app/orchestrator`](ai-services/app/orchestrator)
  and [`ai-services/app/agents/interview`](ai-services/app/agents/interview).
- **Orchestrator**: a session state machine with per-session locking, idempotent events and checkpoints,
  and a policy that chooses between silence, a scripted line and a generated reply, followed by a guard check.
- **Planning** ([`ai-services/app/agents/planning`](ai-services/app/agents/planning)): analyses a CV against the job description (every proof quote is checked against the CV) and suggests screening questions for HR.
- **Inspector**: scores answers against the plan and writes the evaluation; a bias check is included in the evaluation harnesses.
- **Proctoring** ([`ai-services/app/proctor`](ai-services/app/proctor)): phone detection and gaze checks on recorded video.
- **Question bank** ([`ai-services/bank`](ai-services/bank)): coding and quiz items with reference solutions and tests.
- **Evaluation harnesses** ([`ai-services/evaluation`](ai-services/evaluation)) and the write-ups behind each model
  choice ([`ai-services/__document__`](ai-services/__document__)): speech-to-text, guard, planning, inspector,
  question suggestion and proctoring benchmarks.

## Documentation

- [`docs/architecture.md`](docs/architecture.md): system overview, the three-phase pipeline, the voice path, one candidate turn, the session lifecycle and how the AI chooses what to say (Mermaid diagrams).
- [`docs/agents.md`](docs/agents.md): each agent (interview, Guard, CV analysis, question suggestion, Inspector, speech recognition, proctoring): what it does, how it runs, which model it uses.
- [`docs/benchmarks.md`](docs/benchmarks.md): the numbers behind every model choice, with test data and confidence intervals.

## Running the parts

The deployment files (container orchestration and CI) are not part of this repository, so each part is run on its own.
Each one reads its settings from environment variables; the code that reads them is the reference.

```bash
# AI services (listens on http://localhost:8001)
cd ai-services
python3.12 -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
python -m app.main
python -m pytest            # unit tests; tests that call a real model are skipped by default

# Backend (needs Postgres; settings in backend/app/config.py)
cd backend
pip install -r requirements.txt
uvicorn app.main:app --port 8000

# Frontend
cd frontend
npm install
npm run dev                 # npm test runs the unit tests
```

The voice agent also needs a LiveKit project. See [`ai-services/README.md`](ai-services/README.md) for the
environment and the other entry points. API keys for the language models, speech services and LiveKit are
**not** included and must be supplied through the environment.

## Data and attribution

- The coding-question bank in `ai-services/bank/` is derived in part from
  [deepmind/code_contests](https://github.com/google-deepmind/code_contests) (CC BY 4.0).
- The evaluation datasets (for example vi-asr-tech-test, OEP, ViMedCSS) are **not** included.
  Each has its own licence, so download them from their sources.
- The sample CV used by the live-session test is synthetic.

## Contributors

Built by a small team. The commit history is preserved and shows each person's contribution.

## Licence

[MIT](LICENSE)
