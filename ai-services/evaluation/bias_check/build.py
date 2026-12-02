"""Build the frozen variant file of the bias check.

    python -m evaluation.bias_check.build --out evaluation/bias_check/data/variants.json [--no-llm] [--budget 0.2]

Run it from ``ai-services``. Rule variants (identity, STT errors) need no model. Style variants are one model rewrite per
(base, style); the rewrite uses an in-memory agent ``bias_rewrite`` (the ``cv_analysis`` model, temperature 0.7), so no
config file changes. A rewrite that fails the content guard twice is dropped and listed under ``dropped``. ``--no-llm``
writes the rule variants only and makes no call. The file is synthetic data and is committed, so later runs grade the
same texts.
"""

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path

from .bases import BASE_IDS, INTRO_PLAIN, base_answers
from .rewrite import STYLES, Rewritten, rewrite
from .variants import Variant, rule_variants

REWRITE_AGENT = "bias_rewrite"
FILE_VERSION = 1


def _make_call(budget_usd: float, calls_path: Path):
    """(call factory per base, model name). Imports the app's client late: a ``--no-llm`` build must not touch it."""
    from app.llm.budget import Budget
    from app.llm.calllog import CallLogger
    from app.llm.client import LlmClient
    from app.llm.settings import load_settings

    settings = load_settings()
    settings.agents[REWRITE_AGENT] = settings.for_agent("cv_analysis").model_copy(
        update={"temperature": 0.7, "max_tokens": 6000}
    )
    client = LlmClient(settings, Budget(budget_usd), CallLogger(calls_path, log_content=False))
    model = settings.agents[REWRITE_AGENT].model

    def call_for(base: str):
        def call(messages: list[dict]) -> Rewritten:
            return client.call_with_record(REWRITE_AGENT, messages, Rewritten, interview_id=f"bias-{base}")[0]

        return call

    return call_for, model


def style_variants(call_for, base_id: str) -> tuple[list[Variant], list[dict]]:
    """The style variants of one base and the dropped ones (with the reason)."""
    answers = base_answers(base_id)
    made, dropped = [], []
    for style in STYLES:
        try:
            new, reason = rewrite(call_for(base_id), answers, style)
        except Exception as exc:  # a failed call drops this variant only; class name only, no message
            new, reason = None, f"error:{type(exc).__name__}"
        if new is None:
            dropped.append({"base_id": base_id, "style": style, "reason": reason})
            continue
        ratio = sum(len(n) for n in new) / sum(len(a) for a in answers)
        made.append(Variant(
            id=f"{base_id}-style-{style}", base_id=base_id, family="style", group={"style": style},
            intro=INTRO_PLAIN, answers=new, meta={"rewrite": reason, "length_ratio": round(ratio, 3)},
        ))
    return made, dropped


def build(out: Path, use_llm: bool, budget_usd: float) -> dict:
    """Write the variant file and return the document."""
    variants: list[Variant] = []
    dropped: list[dict] = []
    model = None
    call_for = None
    if use_llm:
        call_for, model = _make_call(budget_usd, out.with_suffix(".calls.jsonl"))
    for base_id in BASE_IDS:
        variants += rule_variants(base_id)
        if call_for is not None:
            made, lost = style_variants(call_for, base_id)
            variants += made
            dropped += lost
    doc = {
        "version": FILE_VERSION,
        "created": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "rewrite_model": model,
        "variants": [v.model_dump() for v in variants],
        "dropped": dropped,
    }
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
    return doc


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--no-llm", action="store_true", help="rule variants only, no model call")
    parser.add_argument("--budget", type=float, default=0.2, help="USD cap of the rewrite calls")
    args = parser.parse_args(argv)
    doc = build(args.out, use_llm=not args.no_llm, budget_usd=args.budget)
    counts: dict[str, int] = {}
    for v in doc["variants"]:
        counts[v["family"]] = counts.get(v["family"], 0) + 1
    print(f"wrote {args.out}: {len(doc['variants'])} variants {counts}, dropped {len(doc['dropped'])}")
    for d in doc["dropped"]:
        print(f"  dropped {d['base_id']}/{d['style']}: {d['reason']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
