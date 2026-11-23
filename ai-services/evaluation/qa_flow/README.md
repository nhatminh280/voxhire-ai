# Q&A flow simulator

Replays single Q&A decision points through the real interview agent (`LiveInterview`, prompt v7 or
`--prompt v8`, real LLM) to compare two versions of the code, e.g. before and after D4/D5 (commit `999d0e9` vs HEAD).

Each case in `cases.json` freezes one moment: the current main question (junior AI Engineer plan, 6 main
questions), the follow-ups already said under it (the quota, 1/2 or 2/2) and the candidate's last words. The
agent is called once (`next_turn(ctx, "qa_answer")`) and the result is classified from the reply alone:

- `moved_on`: a new main question was asked or the Q&A ended (`main_index` set, or `end_qa`);
- `held`: the same main question is still current (a follow-up, a re-ask, a fixed line).

| Group | expect | Meaning |
|---|---|---|
| `no_content` | hold | "data file", "có", ...: nothing to evaluate (6 cases) |
| `asks_back` | hold | the candidate asks the agent back (2 real lines of 07/11, 2 invented; ab2 reads 2/2 on the old tree and 1/2 at HEAD, where the line answering the first asks-back is free; an asks-back with free replies left reaches the model even at 2/2, e.g. ab3) |
| `off_topic` | hold | 15+ words about something else (6 cases) |
| `good_quota_full` | move_ok | a good answer, quota 2/2: moving on is right |

A `hold` case that moved on is a **premature skip**; a `move_ok` case that held is a **wrongful hold**. A run
with an exception or an LLM error (`llm_error`) is an **error** and is left out of the rates.

## Run

From the repo root, once per tree. The API key must be in the process environment: `load_dotenv()` does not find the repo `.env` from an exported tree, so export it (or `set -a; . ./.env; set +a`) before the old-tree run:

```bash
# new code (HEAD)
PYTHONPATH=ai-services python ai-services/evaluation/qa_flow/run.py --runs 3 --label new

# old code: export the tree, then point PYTHONPATH at it (run.py itself is the same file)
git archive 999d0e9 ai-services configs | tar -x -C /tmp/qa-old
PYTHONPATH=/tmp/qa-old/ai-services python ai-services/evaluation/qa_flow/run.py --runs 3 --label old
```

Options: `--cases`, `--runs` (default 3), `--out` (default `out/results-<label>.json`), `--label`,
`--budget` (USD cap for all calls, default 1; the run stops when it is reached), `--group` (repeatable).

## Output

- stdout: one line per run (case, quota, outcome, `move`, `final_source`, latency, flags), then the headline table by
  follow-ups used (1/2: the model is asked; 2/2: the code decides, deterministic, so repeats add nothing), a table per
  group, a table per group and quota, and a total line. Model text is never printed.
- `out/results-<label>.json`: per-run `move`, `final_source`, latency, and the model text; `out/calls-<label>.jsonl`:
  the LLM call log. `out/` is git-ignored.

## Limits

One model, invented cases (except the real 07/11 lines), few runs per case: read the numbers as a smoke test
of the two paths (quota full: the code decides; quota 1/2: the model decides), not as a benchmark. Compare only
runs of the same round. The simulator uses only names that exist at both commits; keep it that way.
