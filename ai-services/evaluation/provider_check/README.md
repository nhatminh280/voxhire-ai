# Provider check: gemma on default routing vs pinned providers

Spot-check for the latency work (`docs/orchestrator/thiet-ke-do-tre.md`): does pinning gemma to Friendli, then
CoreWeave (`provider` in `extra_body` of `[agents.interview]` and `[agents.guard]` in `configs/llm.toml`) keep the
questions the same and make the calls faster and steadier than OpenRouter's default routing?

Each point is a logged `interview` call from `llm-calls.jsonl` (Q&A turn, move dig / clarify / next / lower; person
sessions first, spread across sessions, identical contexts once). Its exact request (system + user messages, byte for
byte, whatever prompt version it was logged with) is sent `--runs` times to each arm, interleaved
default, pinned, default, pinned, so time-of-day effects land on both arms:

- **default**: the config as loaded, with `provider` removed from `extra_body` (a deep copy; the loaded config is
  never changed). Nothing else differs.
- **pinned**: `configs/llm.toml` as loaded (refused when it does not pin both agents).

Every output goes through the real guard (`run_guard`) on the same arm as its generation; `next` replies skip the
guard, as in the live agent. One attempt per call, no retry, so stalls and timeouts show up as errors. The served
provider of each call comes from the SSE chunks (`LlmCallLog.provider`). Both arms repeat the same prompt, so run 2
may benefit from provider-side prompt caching on both sides alike.

## Run

From `ai-services/`, key in `.env` (loaded by the app's LLM client; never printed):

```bash
# dry run: 2 points, 1 run each, under 0.01 USD
.venv/bin/python -m evaluation.provider_check.run --points 2 --runs 1 --budget 0.01

# the spot-check: 30 points, 2 runs per arm (about 0.05 USD), logs of this checkout and the main one
.venv/bin/python -m evaluation.provider_check.run --points 30 --runs 2 --budget 0.1
```

`--log` (repeatable) picks other logs; `--workers` (default 3) is how many points run in parallel (each point's
calls stay sequential).

## Output

`out/run-<timestamp>/` (git-ignored; never overwritten):

- `results.jsonl`: one row per generation, with the question text. Candidate words are here, keep it local.
- `calls-default.jsonl`, `calls-pinned.jsonl`: the LLM client's call logs (content off).
- `metrics.md`: numbers only, per arm: served-provider counts (question and guard), ttft and total median / p90 /
  max, errors and timeouts, move distribution, guard block rate and F-types, question length in words, share of the
  "dựa vào đâu / tiêu chí / vì sao chọn" template, cost. If no pinned call names a provider, a warning heads the page.

Stdout has counts and USD only.

## Tests

```bash
(ulimit -v 4000000; .venv/bin/python -m pytest -q -p no:cacheprovider evaluation/provider_check)
```
