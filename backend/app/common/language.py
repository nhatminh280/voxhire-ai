"""The interview's session language: chosen once by HR, fixed for the session.

HR picks English or Vietnamese on the create form. That choice is stored on
``interviews.language`` and every later step reads it from there: planning
writes the question set in it, the invite email uses it, the voice worker
routes on it (``vi`` -> Orchestrator, ``en`` -> legacy agent), and the live
HR tools (question polishing, speech-to-text) work in it. Nothing changes it
after the draft is created.

Two helpers keep the value in one of exactly two forms:

* ``parse_language`` guards the write: a create request with any other value
  is a 422, so no new row can hold ``"fr"`` or ``"VI-vn"``.
* ``normalize_language`` guards the reads: rows written before the guard
  (and dispatch metadata) still map onto ``"en"`` / ``"vi"``.
"""

SUPPORTED_LANGUAGES: tuple[str, ...] = ("en", "vi")
DEFAULT_LANGUAGE = "en"


def normalize_language(value: object) -> str:
    """``"vi"`` for any Vietnamese tag (``vi``, ``vi-VN``), else ``"en"``."""
    tag = str(value or "").strip().lower()
    return "vi" if tag.startswith("vi") else DEFAULT_LANGUAGE


def parse_language(value: str | None) -> str:
    """Validate a create-form language: blank -> ``"en"``; ``en`` / ``vi``
    (with an optional region, ``vi-VN``) -> the bare code; anything else
    raises ``ValueError``."""
    tag = (value or "").strip().lower()
    if not tag:
        return DEFAULT_LANGUAGE
    base = tag.replace("_", "-").split("-", 1)[0]
    if base not in SUPPORTED_LANGUAGES:
        raise ValueError(
            f"Invalid interview_language {value!r}. "
            f"Use one of: {', '.join(SUPPORTED_LANGUAGES)}."
        )
    return base
