# JD Analysis Skill

Extracts **grounding facts** from a job description for the Planning Agent.

## Philosophy

This skill **only extracts facts** (deterministic, no LLM calls). Reasoning and
content generation (competencies, weights, questions) belong to the LLM — see the
hybrid design in `app/agents/planning/agent.py`.

## Tool

- `extract_requirements(jd_text, position)` → a dict of facts:
  - `required_skills`: skills mentioned in the JD
  - `min_years_experience`, `seniority_level`
  - `nice_to_have`
  - `domain`: backend / frontend / data / devops / ai (used for the problem bank)

Matching is strict (word boundaries + aliases), so `go` does not match inside
`google` and `java` does not match inside `javascript`. `skill_present` is the
single source of truth, shared with the interview-planning skill.

## When to use

Call it **first** in the planning workflow, before matching against the CV.

## Input / Output

- Input: raw JD text (markdown or plain text) — no preprocessing needed.
- Output: a structured dict of facts. The LLM decides competencies and questions
  from these facts.
