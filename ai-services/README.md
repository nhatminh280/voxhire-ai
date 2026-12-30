# VoxHire AI Services

`ai-services/` holds VoxHire's AI agents. The service exposes REST APIs (`/api/v1/bridge/*`) the backend
calls for follow-up decisions, evaluation reports, question suggestions, candidate ranking,
code review and proctoring checks.

The same Docker image also runs the `interview-agent` worker, with its own command in
`docker-compose.yml`.

## Agents

| Agent | Role |
| --- | --- |
| Planning (`app/agents/planning/`) | Two in-process steps, no agent loop: CV analysis (reads the CV against the JD, keeps only proof quotes that really appear in the CV) and question suggestions for the HR editor (3 technical + 2 behavioral) |
| Inspector Agent | Scores the transcript, assignment result and proctoring events against the plan; rolls up question coverage (planned / asked / skipped); can render the markdown/PDF report (en/vi); the Orchestrator calls it with rendering off |
| Interview Agent worker | Joins the LiveKit room, runs STT and TTS (the words come from the Orchestrator), interviews the candidate, and sends what it hears and the proctoring marks to the Orchestrator, which decides what to say next; it obeys the HR end-of-session control |

## Use cases

- The backend calls ai-services only through `/api/v1/bridge/*` (see [REST API](#rest-api)).
  The AI-led voice screening runs through the Orchestrator.
- The online assessment takes its problems from the bank, so there is no assignment
  generation route.
- There is no plan-generation or refine agent any more (removed with the v1 cleanup). The
  Orchestrator runs CV analysis in the background for an AI screening session that has a CV,
  and `/api/v1/bridge/suggest-questions` reuses it in-process.

## Tech stack

| Area | Technology |
| --- | --- |
| API | Python 3.12, FastAPI, Uvicorn |
| Agent framework | Microsoft Agent Framework (`agent-framework`) |
| Voice worker | `livekit-agents[openai,silero,turn-detector]` |
| AI provider | Any OpenAI-compatible LLM/STT/TTS endpoint (self-hosted vLLM, Kokoro and `tts-vi` by default) |
| Config | pydantic-settings, YAML config, secret-only `.env` loading |
| HTTP | httpx |
| Reports | markdown, fpdf2, matplotlib |
| Vietnamese TTS prep | `sea-g2p` |
| Observability | OpenTelemetry OTLP exporter, Phoenix-compatible endpoint |

## Architecture

CV analysis and question suggestions (`app/agents/planning/`):

```text
JD + CV text
  -> analyze_cv: one model call (`cv_analysis` in configs/llm.toml) returns JD skills, CV
     evidence and gaps; a proof quote that is not in the CV text is dropped; any failure
     returns None and the caller goes on without a CV plan
  -> Orchestrator: when CV analysis is enabled, create_v2 starts it in the background for a screening / ai
     session with a CV; the plan comes back as the `cv_plan_ready` event
  -> suggest_questions (bridge route): reuses analyze_cv, then one model call writes 3 technical
     and 2 behavioral questions; nothing is must-ask until HR ticks it
```

HR's approved questions arrive in the session body (`screening.questions`, each with its competency, probe and
follow-up limit) and the Orchestrator asks them. During the session the HR observer can queue more questions
(`hr_question_added`).

Interview Agent worker flow:

```text
LiveKit dispatch metadata: { session_id, config }   (a dispatch without session_id ends the job)
  -> run_v2_session reads the session from the Orchestrator (GET /sessions/{id})
  -> AI screening: build an AgentSession (STT, TTS, VAD) that only speaks what the Orchestrator
     answers; each candidate turn goes to the Orchestrator as an event and comes back as actions
     (say a line, end the session, ...)
  -> online assessment and observed sessions run silently: ticks and proctoring signals only
  -> high proctoring signals become marks, shown live to HR and sent to the Orchestrator;
     the candidate hears nothing
```

v2 is the only contract between the worker and the Orchestrator. Leave `ORCHESTRATOR_CONTRACT` unset
(or set it to `v2`, as `docker-compose.yml` does); any other value, `v1` included, makes the Orchestrator refuse to start,
and the worker too when the value is in the process environment (a value only in `.env` is ignored by the worker). The worker also needs `ORCH_KEY_WORKER`.

## REST API

`GET /health` is the liveness probe. Every route under `/api/v1/bridge` needs the
`X-Service-Key` header to equal `AI_BRIDGE_KEY` (503 when the key is not configured, 401 when
it is wrong).

| Method | Path | Purpose |
| --- | --- | --- |
| `POST` | `/api/v1/bridge/followup` | One follow-up decision for a candidate's answer (never 5xx: on failure `kind="none"`) |
| `POST` | `/api/v1/bridge/evaluate` | The screening report, graded by the Inspector from the backend's evidence |
| `POST` | `/api/v1/bridge/code-review` | The Inspector's review of each online-assessment coding task; it never changes a score |
| `POST` | `/api/v1/bridge/suggest-questions` | 3 technical and 2 behavioral question suggestions from the CV and JD |
| `POST` | `/api/v1/bridge/rank-candidates` | Rank the candidates of a position after their interview scores |
| `POST` | `/api/v1/bridge/compare-candidates` | Compare two candidates with the same score as the ranking |
| `POST` | `/api/v1/bridge/proctor/analyze` | Server re-check of one proctored phase's recorded video (and audio in the online assessment) |
| `POST` | `/api/v1/bridge/integrity` | Risk level, reasons and findings of one phase from stored integrity events (no model) |

The Orchestrator (`python -m app.orchestrator.serve`, port 8002) has its own REST surface
for sessions: see `app/orchestrator/api/serve_v2.py` (the v2 contract; the v1 routes were removed).

## Configuration

Non-secret values live in `../configs/ai-services.yml`. Secrets come from the repo-root
`.env` or the environment.

Main groups:

| Group | Examples |
| --- | --- |
| REST server | `mcp_host`, `mcp_port` (the bind of `app.main`; the names are historical) |
| LLM defaults | `openai_base_url`, `planning_model` (the fallback model of the other purposes; the `planning_*` knobs next to it are no longer called) |
| Assignment | `assignment_model`, `assignment_temperature`, `assignment_max_tokens` |
| HR Assist | `coding_assistant_model` (temperature fixed at 0.2) |
| Inspector | `inspector_model`, `inspector_temperature`, `inspector_max_tokens` |
| Interview worker | `livekit_url`, `agent_name`, `language`, `duration_minutes` |
| Question engine | `question_engine_enabled` (kill switch, default false), `per_question_silence_sec`, `question_reprompt_max`, `question_babble_min_words` |
| STT/TTS | `stt_base_url`, `stt_model`, `tts_base_url`, `tts_voice`, plus the Vietnamese variants |
| Observability | `otel_enabled`, `otel_otlp_endpoint`, `otel_console`, `otel_sensitive` |

Typical secrets:

- `OPENAI_API_KEY`
- `STT_API_KEY`
- `KOKORO_API_KEY`
- `STT_VI_API_KEY`
- `TTS_VI_API_KEY`
- `LIVEKIT_API_KEY`
- `LIVEKIT_API_SECRET`

For self-hosted endpoints (vLLM, Kokoro, `tts-vi`), set the keys to `local` — the LiveKit
OpenAI plugin rejects an empty key even when the server needs none.

## Running locally

```bash
cd ai-services
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python -m app.main
```

The server listens on <http://localhost:8001> by default.

The real worker is usually run with Docker Compose because it needs a LiveKit server
(set `LIVEKIT_URL`, `LIVEKIT_API_KEY` and `LIVEKIT_API_SECRET` in `.env`):

```bash
docker compose --profile ai up -d --build ai-services interview-agent
```

## Tests

```bash
cd ai-services
pip install -r requirements-dev.txt
python -m pytest                                   # pytest.ini testpaths
```

## Orchestrator, Interview core and Proctor

`app/orchestrator/`, `app/agents/interview_core/`, `app/llm/` and `app/proctor/` hold the
interview-flow orchestrator, the Interview core and the proctoring logic. The backend and the
voice worker reach the Orchestrator over HTTP (see below). Run its tests with
`python -m pytest -q test/orchestrator` and the offline runner with
`python -m app.orchestrator.run --all --quiet`; see
[`__document__/orchestrator.md`](__document__/orchestrator.md).

## Layout

```text
ai-services/
├── app/
│   ├── main.py
│   ├── config.py
│   ├── api/            # bridge router (/api/v1/bridge/*)
│   ├── agents/
│   │   ├── planning/
│   │   ├── inspector/
│   │   ├── interview/      # LiveKit worker
│   │   ├── interview_core/
│   │   ├── ranking/
│   │   └── bridge/
│   ├── orchestrator/   # interview-flow state machine (own service, port 8002)
│   ├── proctor/
│   ├── asr_fix/
│   ├── contracts/
│   ├── llm/
│   ├── infra/
│   ├── schemas/
│   └── skills/
├── mock/
├── scripts/
├── test/
├── requirements.txt
├── requirements-dev.txt
└── Dockerfile
```

## Development notes

- `app/config.py` deliberately reads only a few secret fields from `.env`; model names and
  base URLs belong in the YAML or the runtime environment.
- The backend keeps its own copy of the assignment/plan schemas; when the output contract
  changes, update the backend and its tests too.
- `scripts/prefetch_models.py` downloads the LiveKit plugin assets during the Docker build
  so the worker starts reliably.
- `otel_sensitive=true` can record prompt/response content in traces; only enable it in a
  safe development environment.
- Qwen3 served by vLLM must run with thinking disabled server-side (custom chat template),
  because the agents never send `chat_template_kwargs`.

## Orchestrator (Vietnamese interviews)

`app/orchestrator/` is the interview state machine that drives Vietnamese (`vi`) sessions; the LiveKit worker talks to it over
HTTP (port 8002). Run it with
`python -m app.orchestrator.serve`. How to run locally, env vars and limits:
[`__document__/orchestrator.md`](__document__/orchestrator.md). The `orchestrator` service in
`../docker-compose.yml` runs it next to its own Postgres database.
