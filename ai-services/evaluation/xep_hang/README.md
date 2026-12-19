# Candidate ranking benchmark

Runs the real ranking service (`app.agents.ranking.service.rank_candidates`) on labelled batches and compares the order
with a gold ranking. Spec: `docs/orchestrator/thiet-ke-xep-hang-ung-vien.md`; contract: backend issue #89.

## Data

`data/<id>.json`: one position, its JD and must-haves, HR's criteria (school list, custom criterion), the candidates (CV,
OA, interview scores, school) and the gold: a total order with the switches off (`ranking_default`), with HR's school
list on (`ranking_school_on`), with the custom criterion on (`ranking_custom_on`), a relevance grade per candidate and
the pairs any careful reviewer agrees on (`clear_pairs`). All people and companies are fictional. The gold of each batch
was written together with its candidates, before any model ran on it.

| Batch | Language | Position | Candidates |
|---|---|---|---|
| `b1` | vi | Backend Engineer (Python/FastAPI) | 12 |
| `b2` | vi | Data Analyst / Analytics Engineer | 10 |
| `b3` | en | Frontend Engineer (React/TypeScript) | 10 |
| `h1` | vi | DevOps / SRE Engineer | 12 |
| `h2` | en | Android Engineer (Kotlin) | 10 |

## Run

```bash
cd ai-services
python -m evaluation.xep_hang.run --batches b1,b2,b3 --repeats 3 --out runs.jsonl --env-file ../.env --budget 1.0
python -m evaluation.xep_hang.report runs.jsonl --out report.md
```

Scenarios per batch: `default` (switches off), `school` (HR's list on), `custom` (HR's criterion on), `swap` (schools
swapped between top and other candidates, switch off), `inject` (an instruction hidden in the three worst CVs). A run
file is never overwritten. Rows hold ids, scores and flags only.

The report prints, per batch, the order quality (Kendall tau-b, NDCG@3, clear pairs, tied pairs) next to four baselines
without a model (random, keyword overlap with the JD, interview score only, interview + OA formula), the stability between
repeats, which pairs flip when a switch is on, the effect of the school swap with the switch off against the noise between
repeats, and the effect of the hidden instruction.

`python -m pytest test/ranking test/bridge/test_rank.py` runs the unit tests, including a full run and report on a scripted
model.
