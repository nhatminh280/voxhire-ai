"""
JD Analysis tools — grounding facts for the Planning Agent.

Hybrid philosophy (see the agent design):
  - Tools ONLY extract *facts* from the JD (deterministic keyword/regex, no LLM).
  - *Reasoning & content generation* (competencies, weights, questions, rubric)
    belongs to the LLM — templates are NEVER hardcoded in tools.
  - Why tools don't call the LLM themselves: each tool call is a round-trip; for
    extraction, heuristics are fast and accurate enough, saving the
    "intelligence" for the LLM's synthesis.

Matching is STRICT (word-boundary + aliases) to avoid the classic substring false
positives: "go" inside "google/good/ago", "java" inside "javascript", while
"nodejs/k8s/postgres" would NOT match their canonical forms. ``skill_present``
here is the single source of truth, shared with the planning skill.
"""

import re
from typing import Annotated

from agent_framework import tool
from pydantic import Field

# Seniority level mapping from JD keywords
_LEVEL_KEYWORDS = {
    "junior": ["junior", "fresher", "entry", "intern", "0-2 year", "1 year"],
    "mid": ["mid", "intermediate", "2-5 year", "3 year", "4 year"],
    "senior": ["senior", "5+ year", "6+ year", "7+ year", "lead", "principal", "staff"],
    "manager": ["manager", "head of", "director", "vp of", "engineering manager"],
}

# When several levels appear (e.g. "Senior ... 1 year leading a team"), ties go
# to the HIGHER level — senior JDs often contain junior keywords by accident, not
# the other way round.
_LEVEL_RANK = {"junior": 0, "mid": 1, "senior": 2, "manager": 3}

# Common skill groups per domain — the CANONICAL name of each skill.
# Only tokens that are safe with word boundaries are listed; ambiguous single
# tokens ("r", "rest") are skipped to avoid false positives ("rest" in "interest"…).
_TECH_SKILL_DOMAINS = {
    "backend": ["python", "java", "go", "rust", "scala", "kotlin", "c#", "c++",
                "dotnet", "php", "laravel", "ruby", "rails", "node", "express",
                "nestjs", "django", "fastapi", "flask", "spring", "graphql", "grpc",
                "sql", "postgresql", "mysql", "mongodb", "redis", "elasticsearch",
                "kafka", "rabbitmq", "docker", "kubernetes"],
    "frontend": ["react", "react native", "vue", "angular", "svelte", "typescript",
                 "javascript", "css", "html", "sass", "tailwind", "nextjs", "vite",
                 "webpack", "flutter", "swift"],
    "data": ["pytorch", "tensorflow", "pandas", "numpy", "spark", "hadoop", "flink",
             "airflow", "dbt", "snowflake", "bigquery", "databricks", "tableau",
             "machine learning", "llm", "rag", "fine-tuning"],
    "devops": ["ci/cd", "terraform", "ansible", "aws", "gcp", "azure", "helm",
               "jenkins", "gitlab", "prometheus", "grafana", "nginx", "linux"],
    "ai": ["langchain", "openai", "anthropic", "huggingface", "transformers",
           "vector database", "pinecone", "weaviate", "ollama", "embedding",
           "prompt engineering", "agent", "rag"],
}

# Surface variants (abbreviations / synonyms) BEYOND the canonical name. Only REAL
# synonyms are listed — the word-boundary check below already blocks in-word false
# positives, so meaningless variants are not needed.
_SKILL_VARIANTS = {
    "go": ["go", "golang"],
    "node": ["node", "nodejs", "node.js"],
    "javascript": ["javascript", "js"],
    "typescript": ["typescript", "ts"],
    "postgresql": ["postgresql", "postgres", "psql"],
    "mongodb": ["mongodb", "mongo"],
    "kubernetes": ["kubernetes", "k8s"],
    "nextjs": ["nextjs", "next.js", "next js"],
    "react": ["react", "reactjs", "react.js"],
    "react native": ["react native", "react-native"],
    "c#": ["c#", "csharp"],
    "c++": ["c++", "cpp"],
    "dotnet": ["dotnet", ".net", "asp.net"],
    "rails": ["rails", "ruby on rails", "ror"],
    "express": ["express", "express.js", "expressjs"],
    "nestjs": ["nestjs", "nest.js"],
    "tailwind": ["tailwind", "tailwindcss"],
    "huggingface": ["huggingface", "hugging face"],
    "machine learning": ["machine learning", "ml"],
    "ci/cd": ["ci/cd", "cicd", "ci-cd"],
    "fine-tuning": ["fine-tuning", "fine tuning", "finetuning"],
    "vector database": ["vector database", "vector db", "vectordb"],
    "prompt engineering": ["prompt engineering", "prompting"],
}

_VALID_LEVELS = ("junior", "mid", "senior", "manager")


def _variants(skill: str) -> list[str]:
    return _SKILL_VARIANTS.get(skill.lower(), [skill.lower()])


def _token_present(token: str, text_lower: str) -> bool:
    """Match ``token`` as ONE unit: no extra alphanumeric character on either side.

    Blocks "go" in "google", "java" in "javascript"… while still letting "ci/cd"
    (the "/" counts as a boundary) and "node.js" match correctly.
    """
    return re.search(
        rf"(?<![a-z0-9]){re.escape(token)}(?![a-z0-9])", text_lower
    ) is not None


def skill_present(skill: str, text_lower: str) -> bool:
    """Does this canonical skill appear in the text (alias-aware, boundary-safe)?

    Shared source of truth for both the JD-analysis and interview-planning skills.
    ``text_lower`` MUST already be ``.lower()``-ed (called often, so it doesn't lower).
    """
    return any(_token_present(v, text_lower) for v in _variants(skill))


def detect_domain(text_lower: str, position: str = "") -> str:
    """Guess the main domain from the position + JD text (used for the problem bank)."""
    blob = f"{position} {text_lower}".lower()
    scores = {
        domain: sum(1 for skill in skills if skill_present(skill, blob))
        for domain, skills in _TECH_SKILL_DOMAINS.items()
    }
    best = max(scores, key=scores.get)
    return best if scores[best] > 0 else "backend"


def _detect_seniority(text_lower: str) -> str:
    """Score every level and pick the one with the most signals; ties → the higher.

    Unlike the old version (iterate the dict, ``break`` on the first match → wrongly
    biased toward junior), this does not depend on declaration order and is robust
    to keyword-noisy JDs.
    """
    scores = {
        lvl: sum(1 for kw in kws if kw in text_lower)
        for lvl, kws in _LEVEL_KEYWORDS.items()
    }
    best = max(scores, key=lambda lvl: (scores[lvl], _LEVEL_RANK[lvl]))
    return best if scores[best] > 0 else "mid"


@tool(approval_mode="never_require")
def extract_requirements(
    jd_text: Annotated[str, Field(description="Full job description text (markdown ok)")],
    position: Annotated[str, Field(description="Job title / position name")] = "",
) -> dict:
    """Extract grounding FACTS from a job description: required skills, minimum
    years of experience, seniority level, nice-to-have skills, and the primary
    tech domain. These are raw facts — YOU (the planner) decide the competencies,
    weights, and interview questions from them. Call this first."""
    text_lower = jd_text.lower()

    level = _detect_seniority(text_lower)

    # Skill mentions: word-boundary + aliases to match the canonical name, with
    # no duplicates and no false positives.
    required_skills: list[str] = []
    for skills in _TECH_SKILL_DOMAINS.values():
        for skill in skills:
            if skill not in required_skills and skill_present(skill, text_lower):
                required_skills.append(skill)

    # Minimum years of experience: the LOWER BOUND of the first mention
    # ("2-5 years" → 2, "5+ years" → 5, "3 years" → 3). The old version returned 5 for "2-5".
    exp_match = re.search(r"(\d+)\s*(?:-\s*\d+\s*)?\+?\s*years?", text_lower)
    min_years = int(exp_match.group(1)) if exp_match else 0

    # Nice-to-have heuristic
    nice_patterns = r"(?:nice.to.have|bonus|preferred|plus)[:\s]+([^\n.]+)"
    nice_to_have = [m.strip() for m in re.findall(nice_patterns, text_lower)]

    return {
        "required_skills": required_skills,
        "min_years_experience": min_years,
        "seniority_level": level,
        "nice_to_have": nice_to_have,
        "domain": detect_domain(text_lower, position),
    }
