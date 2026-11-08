# VoxHire AI Services

`ai-services/` holds VoxHire's AI agents and MCP tools. The service has two main surfaces:

- REST APIs the backend calls to produce plans, assignments, coding-assistant replies and
  evaluation reports.
- MCP/SSE tools the LiveKit Interview Agent uses to observe, control and record the
  interview in real time.

The same Docker image also runs the `interview-agent` worker, with its own command in
`docker-compose.yml`.

## Agents

| Agent | Role |
| --- | --- |
| Planning Agent | Reads the CV + JD + HR requirements and writes the interview, evaluation and assignment briefs plus a phased question set; reworks the question set from HR feedback (refine) |
| Assignment Agent | Builds a coding or cognitive assignment from the hiring context |
| Coding Assistant | Answers the candidate's questions in the editor when enabled |
| Inspector Agent | Scores the transcript, assignment result and proctoring events against the plan; rolls up question coverage (planned / asked / skipped); renders the markdown/PDF report (en/vi) |
| Interview Agent worker | Joins the LiveKit room, runs STT -> LLM -> TTS, interviews the candidate, publishes the live transcript and phase progress, obeys HR control relays and uses the MCP tools |

## Use cases

- The backend calls `POST /api/v1/planning/plan` in the background when HR creates a
  draft interview, and `POST /api/v1/planning/refine` when HR refines the draft plan.
- The backend calls `POST /api/v1/assignment/generate` to prepare the assignment before
  the candidate joins.
- The backend calls `POST /api/v1/coding-assistant/chat` when the candidate asks the AI
  in the editor.
- The backend calls `POST /api/v1/inspector/evaluate` when the interview ends to produce
  the report.
- The Interview Agent uses `/mcp/sse` to read context, the transcript, code and run logs,
  switch the UI mode, toggle the assistant and end the interview.
- The Assignment Agent tools at `/assignment-mcp/sse` control the AI coding assistant
  according to the assignment type.

## Tech stack

| Area | Technology |
| --- | --- |
| API | Python 3.12, FastAPI, Uvicorn |
| Agent framework | Microsoft Agent Framework (`agent-framework`) |
| MCP | `mcp[cli]`, FastMCP, SSE transport |
| Voice worker | `livekit-agents[openai,silero,turn-detector,mcp]` |
| AI provider | Any OpenAI-compatible LLM/STT/TTS endpoint (self-hosted vLLM, Kokoro and `tts-vi` by default) |
| Config | pydantic-settings, YAML config, secret-only `.env` loading |
| HTTP | httpx |
| Reports | markdown, fpdf2, matplotlib |
| Vietnamese TTS prep | `sea-g2p` |
| Observability | OpenTelemetry OTLP exporter, Phoenix-compatible endpoint |

## Architecture

![How the four agents interact in ai-services](../assets/ai-services-agent-interactions.svg)

Planning Agent flow:

```text
PlanRequest
  -> deterministic grounding: JD requirements, skill match, problem bank
  -> one "analyst" LLM call overlays meaning-aware grounding (falls back to keywords)
  -> HR focus areas (PlanRequest.config) forced into the scored competencies
  -> 3 separate LLM calls, in sequence: interview, evaluation and assignment briefs
  -> a 4th call: the question set — optional phases[] (kinds quiz / qa / coding /
     cognitive), validated and repaired in code, deterministic fallback on failure;
     written in the session language (PlanRequest.language "vi" → Vietnamese
     questions; the briefs stay English)
  -> validated InterviewPlan
  -> HR checklist enforced in code (hr_config.apply_config): sections on/off,
     core Q&A size, must-ask questions (verbatim, flagged required), duration,
     an "HR checklist" section appended to the interview + evaluation briefs
  -> returned to the backend
```

The checklist (`InterviewConfig`, from the HR create form) is applied by the
planning router after whichever runner answered, so it binds the mock provider
too. Refine re-applies it, except the Q&A count: a refine message is newer intent.

Vietnamese sessions run on the Orchestrator. It receives the approved question
set (the plan's `qa` questions, must-ask first) in `overrides.qa_questions`
(B11) and asks ONLY that set, verbatim — its own generated questions were never
reviewed by a human, so they are not used; the clock never cuts a must-ask question. During the session the HR observer can queue more
questions at the end of the Q&A part (`hr_question_added`).

Interview Agent worker flow:

```text
LiveKit dispatch metadata: { interview_id, config }
  -> fetch the context from the backend
  -> create an AgentSession (STT, LLM, TTS, VAD/turn detection)
  -> speak the intro
  -> record the transcript incrementally and publish it live (ui:transcript)
  -> optional question engine: ask the plan's questions verbatim, silence pacing,
     one re-prompt then auto-skip, phase progress broadcast (ui:phase_changed)
  -> obey HR relays: skip a question, mute/unmute the candidate, speak a line, end
  -> react to proctoring, switch to the assignment, end the interview
```

The session is pinned to the candidate's identity, so an HR observer in the room is
never mistaken for the candidate. With `HR_VOICE_ENABLED`, a sidecar STT transcribes the
observer's microphone into transcript turns with role `hr`; those turns never count as
the candidate's answer and never drive the question pacing.

## REST API

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/health` | Liveness probe |
| `POST` | `/api/v1/planning/plan` | Build an `InterviewPlan` from the CV/JD |
| `POST` | `/api/v1/planning/refine` | Rework the plan's question set from HR feedback (one bounded call) |
| `POST` | `/api/v1/assignment/generate` | Build a coding/cognitive assignment |
| `POST` | `/api/v1/coding-assistant/chat` | Coding-assistant reply |
| `POST` | `/api/v1/inspector/evaluate` | Score the interview and build the report |
| `POST` | `/api/v1/hr-assist/transcribe` | HR live question: dictated audio -> text (session-language Whisper) |
| `POST` | `/api/v1/hr-assist/polish` | HR live question: one question in the session language + duplicate check |

## MCP tools

Interview tools at `/mcp/sse`:

| Tool | Role |
| --- | --- |
| `list_active_interviews` | List interviews in progress |
| `get_interview_context` | Candidate info, JD, plan, assignment |
| `get_transcript` | The transcript so far |
| `get_problem_statement` | The assignment content, for the agent to explain to the candidate |
| `get_candidate_code` | The candidate's current code |
| `get_code_run_logs` | The latest code-run result |
| `switch_mode` | Switch the UI between `interview` and `code` |
| `end_interview` | End the interview and leave the room |
| `send_message_to_candidate` | Send a message over the LiveKit data channel |
| `append_transcript_turn` | Write one conversation turn to the backend (roles `agent` / `candidate` only — `hr` turns come from the worker's sidecar, never the LLM) |
| `set_coding_assistant` | Enable/disable the coding assistant in the UI |
| `get_live_snapshot` | A combined snapshot for decision-making |
| `get_sandbox_files` | Files from the Sandpack project (project mode) |
| `analyze_candidate_code` | LLM review of the candidate's code with suggested follow-up questions |

The voice agent only gets a whitelisted subset (see `app/infra/mcp_client.py`); tools such
as `send_message_to_candidate` are left out on purpose because a weak LLM tends to "talk"
through them instead of speaking.

Assignment tools at `/assignment-mcp/sse`:

| Tool | Role |
| --- | --- |
| `enable_coding_assistant` | Enable the AI assistant for a project challenge |
| `disable_coding_assistant` | Disable the AI assistant for a DSA challenge |
| `get_coding_assistant_status` | Read the current assistant state |

## Configuration

Non-secret values live in `../configs/ai-services.yml`. Secrets come from the repo-root
`.env` or the environment.

Main groups:

| Group | Examples |
| --- | --- |
| REST/MCP | `backend_url`, `mcp_host`, `mcp_port`, `internal_service_key` |
| Planning | `openai_base_url`, `planning_model`, `planning_temperature`, `planning_max_tokens` |
| Assignment | `assignment_model`, `assignment_temperature`, `assignment_max_tokens` |
| Coding Assistant | `coding_assistant_model`, `coding_assistant_temperature` |
| Inspector | `inspector_model`, `inspector_temperature`, `inspector_max_tokens` |
| Interview worker | `livekit_url`, `agent_name`, `language`, `mcp_sse_url`, `duration_minutes` |
| Question engine | `question_engine_enabled` (kill switch, default false), `per_question_silence_sec`, `question_reprompt_max`, `question_babble_min_words` |
| HR voice | `hr_voice_enabled` (kill switch, default false) |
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
- `INTERNAL_SERVICE_KEY`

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

Run the Interview Agent in console/mock mode:

```bash
cd ai-services
source .venv/bin/activate
python -m app.agents.interview.agent console
```

The real worker is usually run with Docker Compose because it needs LiveKit
(self-hosted under the `[dev]` profile):

```bash
docker compose --profile dev up -d --build ai-services interview-agent
```

## Tests

```bash
cd ai-services
pip install -r requirements-dev.txt
python -m pytest                                   # pytest.ini testpaths
python -m pytest test/console/test_scripted_run.py # question-engine scripted run
```

## Orchestrator + Interview core (thesis import)

`app/orchestrator/`, `app/agents/interview_core/`, `app/llm/` and `app/proctor/` hold the
interview-flow orchestrator and Interview core imported from the thesis repo. They are not yet
wired to the backend or the voice worker. Run them with
`python -m pytest -q test/orchestrator` and `python -m app.orchestrator.run --all --quiet`;
see [`__document__/orchestrator.md`](__document__/orchestrator.md).

## Layout

```text
ai-services/
├── app/
│   ├── main.py
│   ├── config.py
│   ├── api/
│   ├── mcp/
│   ├── agents/
│   │   ├── planning/
│   │   ├── assignment/
│   │   ├── coding_assistant/
│   │   ├── inspector/
│   │   └── interview/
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
- The Planning Agent writes short, separate briefs to avoid the long / truncated JSON
  failures seen with OpenAI-compatible gateways.
- The backend keeps its own copy of the assignment/plan schemas; when the output contract
  changes, update the backend and its tests too.
- `scripts/prefetch_models.py` downloads the LiveKit plugin assets during the Docker build
  so the worker starts reliably.
- `otel_sensitive=true` can record prompt/response content in traces; only enable it in a
  safe development environment.
- Qwen3 served by vLLM must run with thinking disabled server-side (custom chat template),
  because the agents never send `chat_template_kwargs` — see `deploy/README.md`.

## Orchestrator (Vietnamese interviews)

`app/orchestrator/` is the interview state machine that drives Vietnamese (`vi`) sessions; the LiveKit worker talks to it over
HTTP (port 8002) and falls back to the legacy single-LLM path when it is unreachable at session start. Run it with
`python -m app.orchestrator.serve`. How to run locally, env vars, the temporary VoxHire glue (K1-K4) and the slice-1 limits:
[`__document__/orchestrator.md`](__document__/orchestrator.md). Compose requirement for the infra owner:
[`../docs/orchestrator/yeu-cau-infra.md`](../docs/orchestrator/yeu-cau-infra.md).
