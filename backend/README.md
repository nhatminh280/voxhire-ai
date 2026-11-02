# VoxHire Backend

`backend/` is VoxHire's central API. It owns the system's state: HR users, interviews,
CVs, interview plans, LiveKit rooms, transcripts, assignments, recordings, proctoring
events and reports.

The backend never runs an LLM itself. For AI it calls `ai-services` over REST; for
real-time features it calls the LiveKit API to mint tokens, dispatch the Interview Agent
and send data messages into rooms.

## Use cases

- HR users register / log in with JWT.
- HR creates an interview link from a CV, a JD, the job title, extra requirements, a
  language and a time slot.
- The backend extracts the CV, calls the Planning Agent and the Assignment Agent, and
  stores the plan/assignment in Postgres.
- The backend issues a LiveKit join token to the candidate and dispatches
  `interview-agent` when the candidate joins.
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

Creating an interview:

```text
POST /api/v1/interviews/generate-link
  -> read the uploaded CV
  -> extract CV fields/text
  -> call the Planning Agent and the Assignment Agent in parallel
  -> build room_name + meeting_url
  -> store the Interview in Postgres
  -> return the link to HR
```

A candidate joining:

```text
GET /api/v1/interviews/{id}/join-token
  -> check whether the slot is open / expired
  -> mint a LiveKit access token
  -> dispatch interview-agent if no agent is in the room yet
  -> move status scheduled -> in_progress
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
| `POST` | `/api/v1/interviews/generate-link` | CV + JD → plan + assignment + meeting link |
| `GET` | `/api/v1/interviews` | Interviews for the HR user or a service caller |
| `GET` | `/api/v1/interviews/{id}` | Interview details |
| `GET` | `/api/v1/interviews/{id}/join-token` | LiveKit token for the candidate/agent |
| `POST` | `/api/v1/interviews/{id}/end` | End the interview and start the evaluation |
| `GET` | `/api/v1/interviews/{id}/report` | Report as JSON |
| `GET` | `/api/v1/interviews/{id}/report.pdf` | Download the report PDF |
| `GET` | `/api/v1/interviews/{id}/events` | SSE report lifecycle |
| `POST` | `/api/v1/interviews/{id}/proctor-event` | Receive a proctoring signal |
| `POST` | `/api/v1/interviews/{id}/generate-assignment` | Regenerate the assignment |
| `POST` | `/api/v1/interviews/{id}/submit-assignment` | Submit coding/cognitive/sandbox work |
| `POST` | `/api/v1/interviews/{id}/code-assist` | Call the AI coding assistant |
| `GET` | `/api/v1/candidate/{candidate_id}` | Full candidate profile |

Swagger UI: <http://localhost:8000/docs>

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

Some API tests need a Postgres test database reachable via `TEST_DATABASE_URL`.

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
- Endpoints used by both HR and services should use `require_hr_or_service`, which accepts
  either a JWT or `X-Service-Key`.
- `run-code` only supports Python for now and runs a subprocess with a timeout.
- Report generation runs in the background; the frontend should follow `/events` rather
  than wait for `/end` to return a report.
