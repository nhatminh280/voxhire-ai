"""Smoke command: one real call to an agent's model, with the numbers.

    python -m app.llm.smoke --agent interview [--config PATH]

Exit code: 0 ok, 2 API key missing, 1 any other error.
"""

import argparse
from collections.abc import Callable

from pydantic import BaseModel

from app.llm.client import LlmClient
from app.llm.errors import LlmConfigError
from app.llm.settings import load_settings

PROMPT = (
    "Bạn là người phỏng vấn kỹ thuật. Ứng viên vừa nói: 'Em hay dùng "
    "Postgres.' Hãy đặt một câu hỏi đào sâu ngắn bằng tiếng Việt. "
    'Trả về JSON dạng {"move": "...", "question": "..."}.'
)


class SmokeReply(BaseModel):
    """Shape asked of the model in the smoke call."""

    move: str
    question: str


def main(
    argv: list[str] | None = None,
    *,
    client: LlmClient | None = None,
    out: Callable[[str], None] = print,
) -> int:
    """Run the smoke call; return the process exit code."""
    parser = argparse.ArgumentParser(prog="python -m app.llm.smoke")
    parser.add_argument("--agent", required=True)
    parser.add_argument("--config", default=None)
    args = parser.parse_args(argv)
    try:  # bad config file or unknown agent: not a missing-key case
        if client is None:
            client = LlmClient(load_settings(args.config))
        cfg = client.settings.for_agent(args.agent)
    except Exception as err:
        out(f"{type(err).__name__}: {err}")
        return 1
    try:
        _, rec = client.call_with_record(
            args.agent,
            [{"role": "user", "content": PROMPT}],
            SmokeReply,
        )
    except LlmConfigError as err:
        out(f"Missing config: {err}")
        out(
            "Create a .env file in the repo root with the line:\n"
            f"  {cfg.api_key_env}=<your key>"
        )
        return 2
    except Exception as err:  # LlmError or anything unexpected
        out(f"{type(err).__name__}: {err}")
        return 1
    ttft = rec.ttft_s
    out(
        f"agent={args.agent} model={cfg.model} "
        f"ttft_s={'n/a' if ttft is None else f'{ttft:.2f}'} "
        f"total_s={rec.total_s:.2f} "
        f"tokens_in={rec.input_tokens} tokens_out={rec.output_tokens} "
        f"cost={rec.cost_usd:.6f} USD ({rec.cost_source})"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
