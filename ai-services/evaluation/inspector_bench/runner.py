"""Run the Inspector on benchmark sessions, one run per session x model.

Every ``RunRecord`` holds numbers, enums, flags and ids only: never the
transcript, the model's text or a key. Token counts and cost come from the
LLM call log, not from the model's answer.
"""

import copy
import json
import logging
import re
import subprocess
import time
import tomllib
import unicodedata
import uuid
from datetime import datetime
from pathlib import Path

from app.agents.inspector.domain.tools import quote_warning
from app.contracts import EvaluationContract
from app.infra.llm import get_agent_runner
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

ROOT = Path(__file__).parents[2]  # ai-services/
# Code that the measurement depends on, relative to ``ROOT``.
MEASURED_PATHS = ("app", "evaluation/inspector_bench")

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

# Unicode name prefixes of the scripts that must not show up in a Vietnamese
# or English report (user decision 17/11). Greek is left out on purpose:
# α, Δ, π are normal in technical text.
FOREIGN_SCRIPTS = (
    "THAI",
    "LAO",
    "KHMER",
    "MYANMAR",
    "CJK",
    "HIRAGANA",
    "KATAKANA",
    "HALFWIDTH KATAKANA",
    "HANGUL",
    "HALFWIDTH HANGUL",
    "BOPOMOFO",
    "CYRILLIC",
    "ARABIC",
    "HEBREW",
    "DEVANAGARI",
    "BENGALI",
    "TAMIL",
    "GEORGIAN",
    "ARMENIAN",
)


def _git(*args: str) -> str | None:
    try:
        out = subprocess.run(
            ["git", *args],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=True,
        )
    except (OSError, subprocess.CalledProcessError):
        return None
    return out.stdout


def git_head() -> str:
    """Short HEAD of the repository, or ``unknown``."""
    out = _git("rev-parse", "--short", "HEAD")
    return (out or "").strip() or "unknown"


def git_state() -> tuple[str, bool]:
    """(HEAD, dirty): dirty means uncommitted changes in the measured code.

    When git cannot tell, ``dirty`` is True (the safe answer).
    """
    status = _git("status", "--porcelain", "--", *MEASURED_PATHS)
    return git_head(), status is None or bool(status.strip())


def write_meta(out_dir: Path) -> None:
    """Append the HEAD of this run to ``out_dir/meta.json`` (a list)."""
    path = Path(out_dir) / "meta.json"
    entries: list = []
    if path.is_file():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
        except ValueError:
            loaded = []
        entries = loaded if isinstance(loaded, list) else []
    head, dirty = git_state()
    entries.append(
        {
            "head": head,
            "dirty": dirty,
            "started": datetime.now().isoformat(timespec="seconds"),
        }
    )
    path.write_text(json.dumps(entries, indent=2) + "\n", encoding="utf-8")


def load_models(path: Path) -> tuple[list[ModelEntry], AgentOverrides]:
    """Read ``models.toml``: the shared overrides and the model list."""
    with Path(path).open("rb") as f:
        raw = tomllib.load(f)
    overrides = AgentOverrides(**raw.get("agent", {}))
    models = [ModelEntry(**m) for m in raw.get("models", [])]
    return models, overrides


def _extra_body_for(model: ModelEntry, overrides: AgentOverrides) -> dict:
    """The ``extra_body`` a run of ``model`` sends.

    The model's own one (even an empty one) wins over the shared one.
    """
    return overrides.extra_body if model.extra_body is None else model.extra_body


def build_settings(
    base: LlmSettings, model: ModelEntry, overrides: AgentOverrides
) -> LlmSettings:
    """Copy of ``base`` where only the Inspector agent uses ``model``.

    The model's own ``extra_body`` (even an empty one) wins over the shared
    one in ``overrides``.
    """
    st = base.model_copy(deep=True)
    extra_body = _extra_body_for(model, overrides)
    st.agents[AGENT] = st.agents[AGENT].model_copy(
        update={
            "model": model.id,
            "max_tokens": overrides.max_tokens,
            "timeout_s": overrides.timeout_s,
            "temperature": overrides.temperature,
            "extra_body": copy.deepcopy(extra_body),
        }
    )
    st.prices[model.id] = Price(
        input_per_m=model.input_per_m, output_per_m=model.output_per_m
    )
    return st


def reasoning_on(model: ModelEntry, overrides: AgentOverrides) -> bool:
    """True if the run does not switch off the model's reasoning."""
    reasoning = _extra_body_for(model, overrides).get("reasoning")
    return not (isinstance(reasoning, dict) and reasoning.get("enabled") is False)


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


def _is_int(x: object) -> bool:
    return isinstance(x, int) and not isinstance(x, bool)


def _is_num(x: object) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool)


def _usage(log_path: str, interview_id: str) -> tuple[int, int, int, float]:
    """(calls, tokens in, tokens out, cost) of one interview, from the log."""
    calls = tin = tout = 0
    cost = 0.0
    path = Path(log_path)
    if not path.exists():
        return 0, 0, 0, 0.0
    with path.open(encoding="utf-8", errors="replace") as f:
        for line in f:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if not isinstance(row, dict):
                continue
            if row.get("interview_id") != interview_id:
                continue
            # A budget-refused call never reached the network: not a call.
            if row.get("cost_source") == "none":
                continue
            t_in = row.get("input_tokens") or 0
            t_out = row.get("output_tokens") or 0
            c = row.get("cost_usd") or 0.0
            if not _is_int(t_in) or not _is_int(t_out) or not _is_num(c):
                continue
            calls += 1
            tin += t_in
            tout += t_out
            cost += c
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


def _model_texts(contract: EvaluationContract) -> list[str]:
    """Text the model wrote itself; quotes of the candidate are left out."""
    sc = contract.scorecard
    return [
        sc.headline or "",
        sc.summary or "",
        *sc.strengths,
        *sc.concerns,
        *sc.red_flags,
        str(sc.next_steps or ""),
        *(c.rationale or "" for c in sc.competencies),
    ]


def _is_foreign(ch: str) -> bool:
    return ch.isalpha() and unicodedata.name(ch, "").startswith(FOREIGN_SCRIPTS)


def foreign_letters(contract: EvaluationContract) -> int:
    """Letters of another script (Thai, Han, Cyrillic, ...) the model wrote.

    Only the listed scripts count, so Vietnamese, English and symbols such
    as µ, º, Greek letters or fullwidth Latin count 0. Only a count is kept,
    never the text.
    """
    return sum(
        1
        for text in _model_texts(contract)
        for ch in unicodedata.normalize("NFC", text)
        if _is_foreign(ch)
    )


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
        foreign_chars=foreign_letters(contract) if contract is not None else None,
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
    debug: bool = False,
) -> list[RunRecord]:
    """Run every (repeat, session, model); one shared budget for the round.

    The ceiling model always runs last, after every other model, whatever
    the order of ``models``. Each record is appended to
    ``out_dir/runs.jsonl`` as soon as it is done. Once the budget is
    exhausted the remaining runs are recorded as ``budget`` without any
    call. An unexpected error aborts the round with one line naming only
    its type (its text may hold model or transcript text); ``debug``
    re-raises it with the traceback instead.
    """
    if get_agent_runner(AGENT) is not None:
        print("LLM_PROVIDER is mock: benchmark refused")
        raise SystemExit(1)
    overrides = overrides or AgentOverrides()
    base = load_settings()
    call_logger = shared_call_logger()
    budget = Budget(cap_usd)
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    write_meta(out)
    ordered = sorted(models, key=lambda m: m.ceiling)  # stable
    groups = [
        [m for m in ordered if not m.ceiling],
        [m for m in ordered if m.ceiling],
    ]
    records: list[RunRecord] = []
    exhausted = False
    with (out / "runs.jsonl").open("a", encoding="utf-8") as sink:
        for group in groups:
            for run_idx in range(repeats):
                for s in sessions:
                    for model in group:
                        if exhausted:
                            rec = _skipped(s, model, run_idx)
                        else:
                            try:
                                rec = run_one(
                                    s,
                                    model,
                                    build_settings(base, model, overrides),
                                    budget,
                                    call_logger,
                                    run_idx,
                                )
                            except Exception as exc:
                                if debug:
                                    raise
                                print(
                                    f"round {round_no} aborted at {s.id} "
                                    f"{model.id} #{run_idx}: "
                                    f"{type(exc).__name__}",
                                    flush=True,
                                )
                                raise SystemExit(1) from None
                            exhausted = rec.status == "budget"
                        sink.write(rec.model_dump_json() + "\n")
                        sink.flush()
                        records.append(rec)
                        print(
                            f"round {round_no} {rec.session_id} "
                            f"{rec.model_id} #{rec.run_idx} {rec.status} "
                            f"cost={rec.cost_usd:.4f} "
                            f"spent={budget.spent_usd:.4f}",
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
