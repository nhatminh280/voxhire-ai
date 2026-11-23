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
provider of each call comes from the SSE chunks (`LlmCallLog.provider`).

**Run 1 is the fair comparison.** From run 2 on, the same prompt is sent again, so provider-side prompt caching can
speed up the repeat, and it can favour the pinned arm (it keeps landing on the same provider, whose cache it hits;
default routing may land on another one). So `metrics.md` splits the latency rows by run, marks run 1 as cold, and
tells you not to compare arm speed on run 2. Latency rows also come in a "including failed calls" form (p90 / max over
every call that has a duration, timeouts included), because the plain rows leave out failed calls, which would make a
stalling arm look faster.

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
  max (overall and per run, plus p90 / max including failed calls), errors and timeouts, move distribution, guard LLM
  block rate (of guard LLM calls) and hard-rule block rate (no guard call is made for those) with F-types, question
  length in words, share of the "dựa vào đâu / tiêu chí / vì sao chọn" template, cost. If no pinned call names a
  provider, a warning heads the page; if the budget stopped the run, the rows per arm are stated.

Rebuild `metrics.md` of an existing run from its `results.jsonl` (numbers only, no API call; works on rows written
by the earlier version too):

```bash
.venv/bin/python -m evaluation.provider_check.metrics evaluation/provider_check/out/run-<timestamp>
```
(Rebuilt this way the budget-stop note is not shown; the run's own `metrics.md` has it.)

Stdout has counts and USD only.

## Tests

```bash
(ulimit -v 4000000; .venv/bin/python -m pytest -q -p no:cacheprovider evaluation/provider_check)
```
