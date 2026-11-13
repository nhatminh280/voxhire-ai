# VoxHire Backend

`backend/` is VoxHire's central API. It owns the system's state: HR users, interviews,
CVs, interview plans, LiveKit rooms, transcripts, assignments, recordings, proctoring
events and reports.

The backend never runs an LLM itself. For AI it calls `ai-services` over REST; for
real-time features it calls the LiveKit API to mint tokens, dispatch the Interview Agent
and send data messages into rooms.

## Use cases

- HR users register / log in with JWT.
- HR creates a draft interview from a CV, a JD, the job title, a language, a time slot,
  optional free-text requirements and an optional interview checklist (`config`: a JSON
  `InterviewConfig` — sections, core Q&A count, duration, focus areas, must-ask
  questions). The checklist is stored on the interview and sent with every plan and
  refine request; an invalid one is a 422.
- The backend extracts the CV and runs the Planning Agent and the Assignment Agent in a
  background task, storing the plan/assignment in Postgres (SSE `plan_ready`).
- HR reviews and refines the plan, then approves it: approval mints the LiveKit room and
  the meeting link, sends the one invite email and schedules the interview.
- The backend issues a LiveKit join token to the candidate and dispatches
  `interview-agent` when the candidate joins.
- HR can join a live interview as an observer and control it (skip a question,
  mute/unmute the candidate, speak through the interviewer, end the session).
- The frontend and the agent sync the transcript, code, Sandpack files, cognitive answers
  and code-run results.
- The backend receives proctoring events from the browser, logs them and broadcasts them
  to the agent in the room.
- The backend uploads CVs, recordings and report PDFs to S3-compatible storage.
- The backend calls the Inspector Agent when an interview ends and emits an SSE event
  when the report is ready.
- HR lists interviews, downloads report PDFs and opens candidate profiles.

## Tech stack

| Area | Technology |
| --- | --- |
| API | Python 3.12, FastAPI, Uvicorn |
| Config | pydantic-settings, YAML config, repo-root `.env` |
| Database | PostgreSQL, SQLAlchemy 2 async, asyncpg |
| Auth | JWT via `python-jose`, bcrypt password hashing |
| Realtime | LiveKit API: access tokens, room data, agent dispatch |
| Files / CVs | `pypdf`, `python-docx`, S3-compatible storage via boto3 |
| Logging | ClickHouse via `clickhouse-connect`, activity/conversation logs |
| HTTP client | httpx |
| Tests | pytest, pytest-asyncio / httpx via the dev requirements |

## Architecture

![Backend interactions with external services](../assets/backend-service-interactions.svg)

Creating an interview (review before link):

```text
POST /api/v1/interviews/draft
  -> read the uploaded CV, extract CV fields/text
  -> store a DRAFT Interview in Postgres (no room, no link yet)
  -> background: Planning Agent + Assignment Agent in parallel -> SSE plan_ready
POST /api/v1/interviews/{id}/plan/refine      (optional, repeatable)
  -> rework the plan's question set from HR's message
PUT  /api/v1/interviews/{id}/plan/questions   (optional, repeatable)
  -> HR's hand edit of the questions inside the existing phases
PUT  /api/v1/interviews/{id}/assignment        (optional, repeatable)
  -> HR's hand edit of the whole test (every problem / quiz question)
PUT  /api/v1/interviews/{id}/plan/briefs       (optional, repeatable)
  -> HR's hand edit of the interview script (the three briefs)
POST /api/v1/interviews/{id}/approve           {reviewed: [questions, assignment, script]}
  -> refuse without HR's three review confirmations (422) or without a test (409)
  -> re-validate the slot (auto re-pick if it was taken)
  -> build room_name + meeting_url
  -> send the invite email
  -> DRAFT -> SCHEDULED
```

`POST /api/v1/interviews/generate-link` is a deprecated alias that runs the three
steps inline in one request — with no HR review, so it answers 410 unless
`allow_unreviewed_links` is on (the test suites turn it on).

A candidate joining:

```text
GET /api/v1/interviews/{id}/join-token
  -> 403 while the interview is still a DRAFT (not approved)
  -> check whether the slot is open / expired
  -> mint a LiveKit access token
  -> dispatch interview-agent if no agent is in the room yet
  -> move status scheduled -> in_progress (candidate joins only)
```

Ending an interview:

```text
POST /api/v1/interviews/{id}/end
  -> move status -> evaluating
  -> run the Inspector Agent in the background
  -> store report/report_path when done
  -> emit the SSE report_ready event
```

## Main API

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/api/v1/health` | Liveness probe |
| `POST` | `/api/v1/auth/register` | Create an HR user and return a JWT |
| `POST` | `/api/v1/auth/login` | HR login |
| `GET` | `/api/v1/auth/me` | Current user |
| `GET` | `/api/v1/interviews/slots` | Free time slots |
| `POST` | `/api/v1/interviews/draft` | CV + JD → DRAFT interview; plan + assignment generated in the background |
| `POST` | `/api/v1/interviews/{id}/plan/refine` | Rework the draft plan's question set from HR feedback |
| `PUT` | `/api/v1/interviews/{id}/plan/questions` | Hand edit of the draft's questions (no LLM; must-ask questions kept) |
| `PUT` | `/api/v1/interviews/{id}/plan/briefs` | Hand edit of the draft's interview script (the three briefs) |
| `PUT` | `/api/v1/interviews/{id}/assignment` | Hand edit of the draft's whole test (problems / quiz questions); draft only |
| `POST` | `/api/v1/interviews/{id}/approve` | Needs `reviewed: [questions, assignment, script]`; re-validate the slot, mint room + meeting link, send the invite, → SCHEDULED; locks the questions, test and script |
| `POST` | `/api/v1/interviews/{id}/resend-invite` | Re-mint the link from the current public URL and resend (SCHEDULED only) |
| `POST` | `/api/v1/interviews/generate-link` | Deprecated alias: draft + plan + approve in one request, no HR review — 410 unless `allow_unreviewed_links` |
| `GET` | `/api/v1/interviews` | Interviews for the HR user or a service caller |
| `GET` | `/api/v1/interviews/{id}` | Interview details (owning HR or service key only) |
| `GET` | `/api/v1/interviews/{id}/candidate-view` | The candidate room's view: no plan text, report or CV; MCQ key only after submission |
| `GET` | `/api/v1/interviews/{id}/join-token` | LiveKit token: `role=candidate` (publishes, dispatches the agent) or `role=hr` (JWT + owner; subscribe-only observer, mic only when `HR_VOICE_ENABLED`) |
| `POST` | `/api/v1/interviews/{id}/hr/control` | HR observer control: skip / mute / unmute / end (audited) |
| `POST` | `/api/v1/interviews/{id}/send-agent-message` | HR "speak as interviewer" relay into the room |
| `POST` | `/api/v1/interviews/{id}/hr/questions/transcribe` | HR live question: speech-to-text of the dictated draft (session language) |
| `POST` | `/api/v1/interviews/{id}/hr/questions/polish` | HR live question: one question in the session language + duplicate check against the plan |
| `POST` | `/api/v1/interviews/{id}/hr/questions` | HR live question: queue at the end of a part (vi: Orchestrator `hr_question_added`, 409 with the reason; en: relayed to the worker only) |
| `GET` | `/api/v1/interviews/{id}/transcript` | Transcript so far (UI backfill on connect/reconnect) |
| `POST` | `/api/v1/interviews/{id}/transcript/append` | Append a turn (worker, `X-Service-Key`) |
| `POST` | `/api/v1/interviews/{id}/end` | End the interview and start the evaluation |
| `GET` | `/api/v1/interviews/{id}/report` | Report as JSON |
| `GET` | `/api/v1/interviews/{id}/report.pdf` | Download the report PDF |
| `GET` | `/api/v1/interviews/{id}/events` | SSE lifecycle: `plan_ready` (draft plan landed) and `report_ready` |
| `POST` | `/api/v1/interviews/{id}/proctor-event` | Receive a proctoring signal |
| `POST` | `/api/v1/interviews/{id}/proctor-checkpoints` | Worker pushes silent-proctoring checkpoints (service key only; upsert by `checkpoint_id`, keeps the largest `end_ts` / `end_s` / `n_signals`) |
| `GET` | `/api/v1/interviews/{id}/proctor-checkpoints` | Checkpoints for HR (owner or service key), ordered by `start_s`; `[]` when none |
| `POST` | `/api/v1/interviews/{id}/generate-assignment` | Regenerate the assignment |
| `POST` | `/api/v1/interviews/{id}/submit-assignment` | Submit coding/cognitive/sandbox work |
| `POST` | `/api/v1/interviews/{id}/code-assist` | Call the AI coding assistant |
| `GET` | `/api/v1/candidate/{candidate_id}` | Full candidate profile |

Swagger UI: <http://localhost:8000/docs>

### Who may call an interview route

Every `/interviews/{id}/…` route accepts one of three credentials, checked by
`interview_access` in `app/api/deps.py`:

| Credential | Sent as | Grants |
| --- | --- | --- |
| Internal service key | `X-Service-Key` | Everything (worker, MCP tools) |
| HR JWT of the user who created the interview | `Authorization: Bearer …` (`?access_token=` for SSE) | Everything on that interview |
| Candidate link token | `X-Candidate-Token` (`?ct=` for SSE) | Candidate-facing routes of that ONE interview |

The candidate token is the `?t=` part of the meeting link (signed with
`JWT_SECRET`, scope `candidate`, valid until a day past the slot). It opens
`candidate-view`, `join-token`, chat, transcript read, the code / sandbox /
answer sync, run-code, code-assist, submit-assignment, recording upload,
proctor events and `/end`. The HR detail, transcript append, `ui-command`,
`switch-mode`, assistant toggles and `generate-assignment` are staff-only.
Anyone the link is forwarded to holds the token too — it separates the
candidate from HR, it is not an identity check.

## Configuration

Precedence:

```text
environment variables > .env > configs/backend-services.yml
```

`configs/backend-services.yml` only holds non-secret values. Secrets such as the database
URL, the JWT secret, the LiveKit secret, storage keys and the ClickHouse password must
come from an env file or the environment.

Key variables:

| Variable | Role |
| --- | --- |
| `DATABASE_URL` | Async PostgreSQL DSN |
| `JWT_SECRET` | Signs HR access tokens |
| `INTERNAL_SERVICE_KEY` | Lets ai-services call service-only endpoints |
| `LIVEKIT_API_KEY`, `LIVEKIT_API_SECRET` | Token minting and agent dispatch |
| `AI_SERVICE_URL` | ai-services base URL |
| `MINIO_*` | S3-compatible storage for CVs, recordings, reports (the names are historical; any S3 store works) |
| `CLICKHOUSE_*` | System and test-case logs |

## Running locally

Start the infrastructure from the repo root:

```bash
docker compose --profile dev up -d postgres livekit rustfs clickhouse ai-services
```

Run the backend natively:

```bash
cd backend
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --reload --port 8000
```

(`app.main:app` from inside `backend/` — the same import root the container
uses; `backend.app.main:app` from the repo root cannot resolve, `backend/` has
no `__init__.py`.)

Or with Docker Compose:

```bash
docker compose up -d --build backend
```

## Tests

```bash
cd backend
pip install -r requirements-dev.txt
python -m pytest
```

Some API tests need a Postgres test database reachable via `TEST_DATABASE_URL` (they
skip without it). The repo-level integration suite needs no database:

```bash
cd backend
pip install -r ../tests/requirements.txt
python -m pytest ../tests/integration
```

## Layout

```text
backend/
├── app/
│   ├── main.py
│   ├── config.py
│   ├── api/
│   ├── models/
│   ├── schemas/
│   ├── services/
│   ├── databases/
│   ├── common/
│   └── utils/
├── test/
├── requirements.txt
├── requirements-dev.txt
└── Dockerfile
```

## Development notes

- The backend does not import models from `ai-services`; when the assignment / plan /
  evaluation schemas change, update both sides.
- Object storage and ClickHouse are optional in development: the app still starts, but the
  related features degrade.
- Interview routes declare their guard on the decorator:
  `dependencies=[CANDIDATE_OR_STAFF]` or `dependencies=[STAFF_ONLY]` (see the table
  above). Non-interview endpoints used by both HR and services use
  `require_hr_or_service`.
- `run-code` only supports Python for now and runs a subprocess with a timeout.
- Report generation runs in the background; the frontend should follow `/events` rather
  than wait for `/end` to return a report.
