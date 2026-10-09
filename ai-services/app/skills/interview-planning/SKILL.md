# Interview Planning Skill

Provides **grounding** for the Planning Agent while it tailors an interview.

## Philosophy (hybrid)

This skill **does not generate questions, topics or rubrics** from templates. The
LLM reads the CV + JD text directly and writes the tailored content itself. The
tools only cover the parts an LLM tends to get wrong on its own.

## Tools

- `match_skills(cv_markdown, required_skills)` → `matched_skills`, `skill_gaps`,
  `match_score`. A deterministic comparison that stops the LLM from
  "hallucinating" skills the CV never mentions. **Gaps are what the interview
  should dig into.**
- `search_problem_bank(domain, level)` → candidate coding problems, each with
  verified `test_cases`. Used as a **difficulty reference** for the assignment
  brief.

Skill matching is shared with the jd-analysis skill (`skill_present`:
word-boundary + aliases), so matched/gaps stay consistent with `required_skills`.

## Where it fits (`app/agents/planning/agent.py`)

1. `extract_requirements` (jd-analysis skill) → JD facts
2. `match_skills` → matched / gaps
3. `search_problem_bank(domain, level)` → difficulty reference
4. Steps 1–3 form the **keyword grounding** — the base and fallback. One
   "analyst" LLM call then overlays meaning-aware grounding (true seniority,
   evidence per skill, weighted competencies).
5. Three separate LLM calls, run in sequence, write the `interview_brief`,
   `evaluation_brief` and `assignment_brief` as plain markdown. Any brief that
   fails falls back to a deterministic version built from the grounding facts.
