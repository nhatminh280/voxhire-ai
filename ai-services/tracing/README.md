# Tracing the AI layer with Langfuse

`app/tracing.py` sends two kinds of spans to Langfuse over OTLP, one trace per interview (`interview_id`):

- **LLM calls** (generation): agent, model, tokens, cost, time to first token, errors. Fed by `CallLogger.write`, so it
  covers every agent that calls the LLM.
- **Orchestrator events** (span): each event the Orchestrator applies, by type and sender (`worker`, `backend`,
  `sweeper`, `job`), the state after it, the kinds of the actions it produced, and `job_id` when an agent's result comes
  back as an event (`agent_turn`, grading, CV plan). Never candidate text.

Prompts and answers are shown only when the LLM call log keeps them (`log_content` in `LLM_CONFIG`).

## Run it locally

```bash
docker compose -f ai-services/tracing/docker-compose.yml up -d     # UI at http://localhost:3000
```

Login `admin@voxhire.local` / `voxhire-local-1`. Then in `.env`:

```env
TRACING_ENABLED=true
TRACING_PUBLIC_KEY=pk-lf-voxhire-local
TRACING_SECRET_KEY=sk-lf-voxhire-local
# TRACING_ENDPOINT=http://localhost:3000/api/public/otel/v1/traces   (default)
```

Restart the Orchestrator and the AI service. Off by default; with `TRACING_ENABLED` unset nothing is sent.

## Langfuse Cloud instead

Create a project, then point the same variables at it (US region shown; EU is `https://cloud.langfuse.com/...`):

```env
TRACING_ENABLED=true
TRACING_ENDPOINT=https://us.cloud.langfuse.com/api/public/otel/v1/traces
TRACING_PUBLIC_KEY=pk-lf-...
TRACING_SECRET_KEY=sk-lf-...
```

Use test data with a cloud project: it is an outside service.

`PYTHONPATH=. python tracing/demo_session.py` (from `ai-services/`) plays one mock session so a trace shows up without a live call.
