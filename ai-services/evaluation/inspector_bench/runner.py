"""Run the Inspector on benchmark sessions, one run per session x model.

Every ``RunRecord`` holds numbers, enums, flags and ids only: never the
transcript, the model's text or a key. Token counts and cost come from the
LLM call log, not from the model's answer.
"""

import json
import logging
import re
import time
import tomllib
import uuid
from pathlib import Path

from app.agents.inspector.domain.tools import quote_warning
from app.contracts import EvaluationContract, ScoreColumn
from app.llm.budget import Budget
from app.llm.calllog import CallLogger
from app.llm.errors import (
    LlmBudgetExceeded,
    LlmConfigError,
    LlmTransportError,
)
from app.llm.settings import LlmSettings, Price, load_settings
from app.orchestrator.adapters.live.inspector import LiveInspector
from app.orchestrator.adapters.live.session_ports import shared_call_logger

from .schema import (
    AgentOverrides,
    BenchSession,
    ColumnResult,
    ModelEntry,
    RunRecord,
    Status,
)
from .sessions import to_inspector_input

AGENT = "inspector"
LANGUAGE = "vi"
AGENT_LOGGER = "app.agents.inspector.agent"
RETRY_MARK = "attempt 1 ended without finalize_scorecard"
NO_FINALIZE_MARK = "finalize_scorecard"

# Spec sections 7 and 9b: assumed size of one run.
CALLS_PER_RUN = 15
INPUT_TOKENS = 6000
LIKELY_OUTPUT_TOKENS = 300
AGENT_ATTEMPTS = 2


def load_models(path: Path) -> tuple[list[ModelEntry], AgentOverrides]:
    """Read ``models.toml``: the shared overrides and the model list."""
    with Path(path).open("rb") as f:
        raw = tomllib.load(f)
    overrides = AgentOverrides(**raw.get("agent", {}))
    models = [ModelEntry(**m) for m in raw.get("models", [])]
    return models, overrides


def build_settings(
    base: LlmSettings, model: ModelEntry, overrides: AgentOverrides
) -> LlmSettings:
    """Copy of ``base`` where only the Inspector agent uses ``model``."""
    st = base.model_copy(deep=True)
    st.agents[AGENT] = st.agents[AGENT].model_copy(
        update={
            "model": model.id,
            "max_tokens": overrides.max_tokens,
            "timeout_s": overrides.timeout_s,
            "temperature": overrides.temperature,
            "extra_body": dict(overrides.extra_body),
        }
    )
    st.prices[model.id] = Price(
        input_per_m=model.input_per_m, output_per_m=model.output_per_m
    )
    return st


def slug(model_id: str) -> str:
    """Model id made safe for an interview id."""
    return re.sub(r"[^a-zA-Z0-9.-]+", "-", model_id).strip("-")


class _RetryProbe(logging.Handler):
    """Notes whether the agent logged that its first attempt failed."""

    def __init__(self) -> None:
        super().__init__(level=logging.WARNING)
        self.seen = False

    def emit(self, record: logging.LogRecord) -> None:
        try:
            if RETRY_MARK in record.getMessage():
                self.seen = True
        except Exception:  # a bad log call must not break the run
            pass


def _usage(log_path: str, interview_id: str) -> tuple[int, int, int, float]:
    """(calls, tokens in, tokens out, cost) of one interview, from the log."""
    calls = tin = tout = 0
    cost = 0.0
    path = Path(log_path)
    if not path.exists():
        return 0, 0, 0, 0.0
    with path.open(encoding="utf-8") as f:
        for line in f:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if not isinstance(row, dict):
                continue
            if row.get("interview_id") != interview_id:
                continue
            calls += 1
            tin += row.get("input_tokens") or 0
            tout += row.get("output_tokens") or 0
            cost += row.get("cost_usd") or 0.0
    return calls, tin, tout, cost


def _columns(contract: EvaluationContract) -> dict[str, ColumnResult]:
    warning = quote_warning(LANGUAGE)
    return {
        c.name: ColumnResult(
            score=c.score,
            assessed=c.assessed,
            quote_warned=warning in (c.rationale or ""),
            has_evidence=bool(c.evidence),
        )
        for c in contract.scorecard.competencies
    }


def _evaluate_once(
    inspector: LiveInspector, inp
) -> tuple[EvaluationContract | None, Status]:
    try:
        return inspector.evaluate(inp), "ok"
    except LlmBudgetExceeded:
        return None, "budget"
    except LlmConfigError:
        return None, "config"
    except LlmTransportError:
        return None, "transport"
    except ValueError as exc:
        if NO_FINALIZE_MARK in str(exc):
            return None, "no_finalize"
        raise


def run_one(
    s: BenchSession,
    model: ModelEntry,
    settings: LlmSettings,
    budget: Budget,
    call_logger: CallLogger,
    run_idx: int,
) -> RunRecord:
    """One Inspector run on one session; a transport error is re-run once.

    ``settings`` is the per-model result of ``build_settings``.
    """
    interview_id = (
        f"bench-{s.id}-{slug(model.id)}-{run_idx}-{uuid.uuid4().hex[:8]}"
    )
    inp = to_inspector_input(s).model_copy(update={"interview_id": interview_id})
    inspector = LiveInspector(
        budget=budget,
        call_logger=call_logger,
        settings=settings,
        language=LANGUAGE,
    )
    probe = _RetryProbe()
    agent_log = logging.getLogger(AGENT_LOGGER)
    agent_log.addHandler(probe)
    started = time.perf_counter()
    rerun = False
    try:
        contract, status = _evaluate_once(inspector, inp)
        if status == "transport":
            rerun = True
            contract, status = _evaluate_once(inspector, inp)
    finally:
        agent_log.removeHandler(probe)
    wall = time.perf_counter() - started
    calls, tin, tout, cost = _usage(settings.log_path, interview_id)
    sc = contract.scorecard if contract is not None else None
    return RunRecord(
        session_id=s.id,
        model_id=model.id,
        run_idx=run_idx,
        status=status,
        retried_agent=probe.seen,
        rerun_transport=rerun,
        wall_s=round(wall, 3),
        overall=sc.overall_score if sc else None,
        recommendation=sc.recommendation.value if sc else None,
        columns=_columns(contract) if contract is not None else {},
        n_calls=calls,
        tokens_in=tin,
        tokens_out=tout,
        cost_usd=cost,
    )


def _skipped(s: BenchSession, model: ModelEntry, run_idx: int) -> RunRecord:
    """Record of a run not made because the round's budget is spent."""
    return RunRecord(
        session_id=s.id,
        model_id=model.id,
        run_idx=run_idx,
        status="budget",
        retried_agent=False,
        rerun_transport=False,
        wall_s=0.0,
        overall=None,
        recommendation=None,
        columns={},
        n_calls=0,
        tokens_in=0,
        tokens_out=0,
        cost_usd=0.0,
    )


def run_round(
    round_no: int,
    sessions: list[BenchSession],
    models: list[ModelEntry],
    repeats: int,
    cap_usd: float,
    out_dir: Path,
    overrides: AgentOverrides | None = None,
) -> list[RunRecord]:
    """Run every (repeat, session, model); one shared budget for the round.

    Each record is appended to ``out_dir/runs.jsonl`` as soon as it is done.
    Once the budget is exhausted the remaining runs are recorded as
    ``budget`` without any call.
    """
    overrides = overrides or AgentOverrides()
    base = load_settings()
    call_logger = shared_call_logger()
    budget = Budget(cap_usd)
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    records: list[RunRecord] = []
    exhausted = False
    with (out / "runs.jsonl").open("a", encoding="utf-8") as sink:
        for run_idx in range(repeats):
            for s in sessions:
                for model in models:
                    if exhausted:
                        rec = _skipped(s, model, run_idx)
                    else:
                        rec = run_one(
                            s,
                            model,
                            build_settings(base, model, overrides),
                            budget,
                            call_logger,
                            run_idx,
                        )
                        exhausted = rec.status == "budget"
                    sink.write(rec.model_dump_json() + "\n")
                    sink.flush()
                    records.append(rec)
                    print(
                        f"round {round_no} {rec.session_id} {rec.model_id} "
                        f"#{rec.run_idx} {rec.status} "
                        f"cost={rec.cost_usd:.4f} spent={budget.spent_usd:.4f}",
                        flush=True,
                    )
    return records


def estimate(
    sessions_n: int,
    models: list[ModelEntry],
    repeats: int,
    overrides: AgentOverrides,
) -> dict[str, float]:
    """Cost range in USD: ``likely`` (300 output tokens per call) and ``worst``.

    ``worst`` uses ``max_tokens`` for every call and doubles it for the
    agent's second attempt.
    """
    runs = sessions_n * repeats
    likely = worst = 0.0
    for m in models:
        likely += CALLS_PER_RUN * (
            INPUT_TOKENS * m.input_per_m + LIKELY_OUTPUT_TOKENS * m.output_per_m
        )
        worst += (
            AGENT_ATTEMPTS
            * CALLS_PER_RUN
            * (
                INPUT_TOKENS * m.input_per_m
                + overrides.max_tokens * m.output_per_m
            )
        )
    return {
        "likely": likely * runs / 1_000_000,
        "worst": worst * runs / 1_000_000,
    }
