# Follow-up replay: prompt v7 vs v8 (or any two versions)

Replays logged Q&A follow-up decisions through two prompt versions and measures what changes. Each point is a
real moment from `llm-calls.jsonl` where the interview agent chose `dig` or `clarify` (first draft, not a
regeneration). The exact user message (the context) is kept byte for byte; only the system prompt is swapped:

- **v7**: the live prompt, context unchanged.
- **v8**: `prompt_files/interview/v8` and its schema (`move`, `focus`, `kind`, `question`; `focus` is the one concrete
  detail of the last answer the follow-up asks about, in the candidate's words). The context gets the line
  `- **Kiểu hỏi tiếp đã dùng:** ... (gần nhất: ...).` where `context.py` puts it, built from the session's earlier
  follow-ups in the log (their logged `kind` when there is one, else the regex classifier in `classify.py`).

Every output also goes through the real guard (`run_guard`: hard rules, then the guard model) with the same
context. `next` and `hint_request` replies skip the guard, as in the live agent. Allowed moves are the version's
full Q&A move list (the log does not store the per-turn list). A timeout or a bad reply is tried once more.

Only one turn can be replayed (the candidate's next answer is unknown), which is exactly what the problem is about.

## Run

From `ai-services/`, with the key in `.env` (loaded by the app's LLM client; never printed):

```bash
# dry run: 2 points, 1 run each, under 0.01 USD
.venv/bin/python -m evaluation.followup_replay.run --limit 2 --runs 1

# clean set: shared-script and recent person sessions with a readable last answer (30 points on 24/11), about 0.1 USD
.venv/bin/python -m evaluation.followup_replay.run --set clean --runs 3 --budget 0.3 --judge-points 40 \
  $(for f in ~/Desktop/VoxHire-wt/*/ai-services/logs/llm-calls.jsonl ~/Desktop/VoxHire/ai-services/logs/llm-calls.jsonl; do echo --log $f; done)

# clean set, v7 against v9 (round 4: v7 plus minimal edits); same cost
.venv/bin/python -m evaluation.followup_replay.run --set clean --versions v7,v9 --runs 3 --budget 0.3 --judge-points 40 \
  $(for f in ~/Desktop/VoxHire-wt/*/ai-services/logs/llm-calls.jsonl ~/Desktop/VoxHire/ai-services/logs/llm-calls.jsonl; do echo --log $f; done)

# full run: every log of the main checkout and the worktrees (88 person points, 166 in all), about 0.45 USD
.venv/bin/python -m evaluation.followup_replay.run --set all --runs 3 --budget 0.8 --judge-points 40 \
  $(for f in ~/Desktop/VoxHire-wt/*/ai-services/logs/llm-calls.jsonl ~/Desktop/VoxHire/ai-services/logs/llm-calls.jsonl; do echo --log $f; done)
```

| option | meaning |
|---|---|
| `--set human\|clean\|all` | `human` (default): points from sessions a person took part in; `clean`: see below; `all`: also simulated ones |
| `--versions A,B` | the two prompt versions compared (default `v7,v8`); metrics, results and `key.json` use these names. A version with kinds (v8, v9, v10) gets the kinds line; v8 and v9 get the `focus`/`kind` schema, v10 only `kind` (no `focus`: fewer output tokens) |
| `--runs N` | generations per point and version (default 3) |
| `--budget USD` | cap for every call, generation and guard (default 0.8); the run stops there, round by round |
| `--limit N` | only the first N points, spread over sessions (person sessions first) |
| `--judge-points N` | points on the blind page (default 40) |
| `--workers N` | parallel calls (default 4) |
| `--seed N` | seed of the page shuffle and of the run picked per point (default 7) |
| `--log PATH` | a log to read, repeatable (default: this checkout's and `~/Desktop/VoxHire`'s `ai-services/logs/llm-calls.jsonl`) |
| `--human-prefix P` | an extra interview-id prefix to count as a person (repeatable) |
| `--out DIR` | output folder (default: a new `out/run-<timestamp>/`); a folder that already holds a `results.jsonl` is refused, never overwritten. Warning: every file here holds candidate text, so an `--out` outside the git-ignored `out/` can put it into git |

Logs are read once per `call_id` (test stubs on `example.test` are dropped); points with an identical context are
kept once.

### Which sessions are "human"

An interview id counts as a person's when it starts with `m-` (manual live runs) or one of the session prefixes in
`points.HUMAN_PREFIXES` (the uuid sessions of the 04/11-14/11 v1 tests and the 20/11-23/11 v2 tests, taken from the
research, section 2). Everything else is simulated: `qa-sim-*` / `qa-runs-out` / `qa-silence` (the qa_flow
simulator), `smoke*`, `t-1`, and the other uuid sessions (the scripted bot suite of 10-13/11). A new live session
needs `--human-prefix <its id prefix>`.

### The clean set (`--set clean`)

Older person sessions carry garbled STT text, so a follow-up there cannot be judged. The clean set keeps:

1. the shared-script sessions (`m-stt4`, `m-stt5b`, `m-stt6`, `m-r4c`: a person reading a written script), and
2. person sessions whose call is on or after 2026-11-21 00:00 Vietnam time (`points.CLEAN_SINCE`: live STT on Groq
   large-v3 plus whole-turn re-STT from that day),

and of those only points whose **last candidate answer is readable** (`classify.readable`): at least 6 alphabetic
tokens (lower-case, digits and punctuation dropped) and at least 85% of them are either a syllable of the ASR-fix word
list `app/asr_fix/data/vi_words.txt` (multi-syllable entries split into syllables) or a Latin word (ASCII letters, for
tech terms). The run stops if the word list is missing. The rule checks spelling, not sense: a garbled answer made
of real syllables passes (on 24/11 it dropped 6 of 88 person points), so the date and the script do most of the work.
On 24/11 the logs give 30 clean points, all from the four shared-script sessions (not independent of each other).

A `--set bench` (the 30 hand-written cases of benchmark round 7) was not added: those contexts are written by hand in
the retired `adaptive-interview-agents` repo, not built by this app's context builder.

## Output (a new `out/run-<timestamp>/` per run, git-ignored: it holds candidate words)

- `results.jsonl`: one row per generation (move, focus, kind, question text, guard verdict, derived fields).
- `metrics.md`: numbers only, per version, for person sessions (all of them, then apart: independent sessions and
  the shared-script ones m-stt4/m-stt5b/m-stt6/m-r4c) and for all. Columns: the logged v7 reply, v7 replayed, v8
  replayed. Rows: share of the "dựa vào đâu / tiêu chí / căn cứ" frame, share equal to one of the seven example
  questions in the v8 prompt (its "X", the focus, matches any 1–8 words; "-" for a version whose prompt has no example, such as v7 or v9), kind distribution (regex), v8's declared kind (fill rate on dig/clarify, distribution,
  agreement with the regex, the largest share of one declared kind), same kind as the previous follow-up (in the
  session, and under the same main question), guard block rate and F-types / hard rules, leak check, words, move
  mix; and the round-3 rows: share of disguised yes/no follow-ups ("có thể … không?", "… được không?"), v8's focus
  fill rate on dig/clarify, focus words found in the candidate's last answer (pooled), and the share of thin or
  garbled last answers (not `readable`) that got clarify or rephrase. Header notes: only the `interview` agent is replayed (no fallback model), the guard sees the kinds line only
  for v8, and how many points were left off the judge page and why. Only this file's numbers may be copied into the repo.
- `judge.html`: the blind page, see below.
- `pairs.jsonl`: the page's points for a blind (Claude) judge, one per line: `point_id`, `main_question`,
  `last_answer` (its last 500 characters), `earlier_follow_ups`, `A` (line 1 of the page), `B` (line 2). No version.
- `key.json`: which line (1 or 2, so A or B) of each point on the page is v7 or v8. Not in the page or the pairs.
- `calls.jsonl`: the LLM client's call log (contexts and answers).

Metric notes. The frame/kind classifier is a regex (`classify.py`, from the research scan); read it as the size of an
effect, not exact counts. Template, kind, repeat and leak metrics use follow-ups only (`dig`/`clarify`/`challenge`).
"Same kind as previous" compares with the session's last earlier follow-up in the log (drafts, so a regenerated one
counts once). **Leak check**: Latin-script technical tokens in the question that the candidate's turns, the main
question, the CV line and the earlier agent lines never used. A lower-case token that is a syllable of the ASR-fix
Vietnamese word list (`app/asr_fix/data/vi_words.txt`, git-ignored; "theo", "chia", "truy") does not count; the
list also holds a few loanwords ("code", "min"), which are then missed. **Template** = only the unwanted frame
("dựa vào đâu", "tiêu chí", "căn cứ", "cơ sở nào", "dựa trên … để quyết định"); a plain "vì sao bạn dùng X" is
kind `why_chose`, not the template.

## The blind page

`judge.html` is one local file (inline CSS and JS, no network), Vietnamese, light and dark, fine at phone width. Per
point: the main question, the end of the candidate's last answer (the last 500 characters, "…" in front when cut), the follow-ups already said, and two
follow-ups labelled 1 and 2 in shuffled order (v7 is line 1 for half of the points, within one). Choices per point: "tự nhiên hơn" (1 / 2 / ngang nhau), "bám câu trả lời"
(1 / 2 / cả hai / không), "lộ ý / gợi ý đáp án" (1 / 2 / không), plus a free note. Answers are saved in the browser
(`localStorage`, keyed by the points and the exact lines shown, so a rerun with other lines starts clean); "Xuất kết quả" downloads `ket-qua-cham-mu.json` (`point`, `natural`, `grounded`, `leak`, `note`).
Map the 1/2 answers back to versions with `key.json`.

Points are ordered person sessions first, one point per session in turn. For each point and version the page shows
one random successful `dig`/`clarify` run (same rule for both, seeded); the metrics use all runs. A point missing a
follow-up from either version is left off the page.

## Tests

No network: `(ulimit -v 4000000; timeout -s KILL 900 .venv/bin/python -m pytest -q -p no:cacheprovider evaluation/followup_replay/tests)`.
