"""Check the benchmark models against OpenRouter's public model list.

Only ``GET https://openrouter.ai/api/v1/models`` is made: no key, no data
sent, no file written. Prints existence, prices per 1M tokens and whether
the model supports ``tools`` and ``reasoning``.
"""

from dataclasses import dataclass
from pathlib import Path

import httpx

from .schema import ModelEntry

MODELS_URL = "https://openrouter.ai/api/v1/models"
DEFAULT_MODELS = Path(__file__).with_name("models.toml")


@dataclass(frozen=True)
class CheckRow:
    """What OpenRouter says about one model id."""

    id: str
    exists: bool
    input_per_m: float | None = None
    output_per_m: float | None = None
    tools: bool = False
    reasoning: bool = False


def fetch_models() -> dict:
    """Public model list; sends no credentials."""
    resp = httpx.get(MODELS_URL, timeout=30.0)
    resp.raise_for_status()
    return resp.json()


def _per_m(value: object) -> float | None:
    try:
        return round(float(value) * 1_000_000, 6)
    except (TypeError, ValueError):
        return None


def check(models: list[ModelEntry], payload: dict) -> list[CheckRow]:
    """One row per model, in the order of ``models``."""
    listed = {m.get("id"): m for m in payload.get("data") or []}
    rows: list[CheckRow] = []
    for entry in models:
        info = listed.get(entry.id)
        if info is None:
            rows.append(CheckRow(id=entry.id, exists=False))
            continue
        pricing = info.get("pricing") or {}
        params = set(info.get("supported_parameters") or [])
        rows.append(
            CheckRow(
                id=entry.id,
                exists=True,
                input_per_m=_per_m(pricing.get("prompt")),
                output_per_m=_per_m(pricing.get("completion")),
                tools="tools" in params,
                reasoning="reasoning" in params,
            )
        )
    return rows


def format_row(row: CheckRow) -> str:
    """One printable line: ids, flags and prices only."""
    if not row.exists:
        return f"{row.id}: exists=no"
    return (
        f"{row.id}: exists=yes input_per_m={row.input_per_m} "
        f"output_per_m={row.output_per_m} tools={'yes' if row.tools else 'no'} "
        f"reasoning={'yes' if row.reasoning else 'no'}"
    )


def main() -> int:
    from .runner import load_models

    models, _ = load_models(DEFAULT_MODELS)
    for row in check(models, fetch_models()):
        print(format_row(row))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
