"""Runner, model list, cost estimate and CLI of the Inspector benchmark.

``LiveInspector`` is replaced by a fake in module ``runner``; no network
client is ever built and no key is read.
"""

import json
import logging
import shutil
from pathlib import Path

import pytest

from app.contracts import (
    EvaluationContract,
    ScoreColumn,
)
from app.llm.errors import (
    LlmBudgetExceeded,
    LlmConfigError,
    LlmTransportError,
)
from app.llm.settings import AgentLlmSettings, LlmSettings, Price
from app.orchestrator.adapters.live.inspector import _scorecard
from evaluation.inspector_bench import models_check, run, runner
from evaluation.inspector_bench.schema import (
    AgentOverrides,
    ModelEntry,
    RunRecord,
)
from evaluation.inspector_bench.sessions import load_sessions

SESSIONS = (
    Path(__file__).parents[2] / "evaluation" / "inspector_bench" / "sessions"
)
MODELS_TOML = (
    Path(__file__).parents[2] / "evaluation" / "inspector_bench" / "models.toml"
)
AGENT_LOGGER = "app.agents.inspector.agent"


def _agent(model: str, max_tokens: int = 512) -> AgentLlmSettings:
    return AgentLlmSettings(
        base_url="https://example.invalid/v1",
        api_key_env="NO_SUCH_KEY",
        model=model,
        max_tokens=max_tokens,
    )


@pytest.fixture
def base_settings(tmp_path):
    return LlmSettings(
        agents={
            "inspector": _agent("base/model", 2048),
            "interview": _agent("base/interview"),
        },
        prices={"base/model": Price(input_per_m=1, output_per_m=1)},
        log_path=str(tmp_path / "calls.jsonl"),
    )


@pytest.fixture
def gemma():
    return ModelEntry(
        id="google/gemma-4-31b-it", input_per_m=0.20, output_per_m=0.40
    )


@pytest.fixture
def other():
    return ModelEntry(id="vendor/other-m", input_per_m=0.10, output_per_m=0.30)


@pytest.fixture
def mid(tmp_path):
    root = tmp_path / "sessions"
    shutil.copytree(SESSIONS / "be-mid", root / "be-mid")
    (s,) = load_sessions(root)
    return s


def _contract(inp, *, rationale="ok", evidence="e") -> EvaluationContract:
    report = {
        "competencies": [
            {
                "name": c.name.value,
                "score": 3.0,
                "rationale": rationale,
                "evidence": evidence,
            }
            for c in inp.plan.competencies
        ]
    }
    return EvaluationContract(
        interview_id=inp.interview_id, scorecard=_scorecard(inp, report)
    )


class FakeInspector:
    """Stands in for LiveInspector; ``script`` yields results or errors."""

    script: list = []
    calls: list = []
    log_rows: list = []  # (tokens_in, tokens_out, cost) written per call

    def __init__(self, *, budget, call_logger, settings, language):
        self.settings = settings
        self.language = language

    def evaluate(self, inp):
        FakeInspector.calls.append((inp, self.settings, self.language))
        step = FakeInspector.script.pop(0)
        for t_in, t_out, cost in FakeInspector.log_rows:
            row = {
                "interview_id": inp.interview_id,
                "agent": "inspector",
                "input_tokens": t_in,
                "output_tokens": t_out,
                "cost_usd": cost,
                "cost_source": "provider",
                "ts": 1.0,
            }
            with open(self.settings.log_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(row) + "\n")
        if callable(step):
            return step(inp)
        if isinstance(step, BaseException):
            raise step
        return step


@pytest.fixture
def fake(monkeypatch):
    FakeInspector.script = []
    FakeInspector.calls = []
    FakeInspector.log_rows = []
    monkeypatch.setattr(runner, "LiveInspector", FakeInspector)
    return FakeInspector


def _run(mid, model, base_settings, budget=None, idx=0):
    from app.llm.budget import Budget
    from app.llm.calllog import CallLogger

    settings = runner.build_settings(base_settings, model, AgentOverrides())
    return runner.run_one(
        mid,
        model,
        settings,
        budget or Budget(5.0),
        CallLogger(base_settings.log_path, log_content=False),
        idx,
    )


def test_build_settings_overrides_only_inspector(base_settings, gemma):
    st = runner.build_settings(base_settings, gemma, AgentOverrides())
    a = st.agents["inspector"]
    assert (a.model, a.max_tokens, a.timeout_s, a.temperature, a.extra_body) == (
        gemma.id,
        4096,
        120,
        0.3,
        {"reasoning": {"enabled": False}},
    )
    assert st.agents["interview"] == base_settings.agents["interview"]
    assert st.prices[gemma.id] == Price(input_per_m=0.20, output_per_m=0.40)
    # the base settings are untouched
    assert base_settings.agents["inspector"].model == "base/model"
    assert gemma.id not in base_settings.prices


def test_build_settings_deep_copies_extra_body(base_settings, gemma):
    ov = AgentOverrides()
    st = runner.build_settings(base_settings, gemma, ov)
    st.agents["inspector"].extra_body["reasoning"]["enabled"] = True
    assert ov.extra_body == {"reasoning": {"enabled": False}}


def test_build_settings_uses_model_extra_body(base_settings):
    must_think = ModelEntry(
        id="vendor/thinker", input_per_m=2, output_per_m=10, extra_body={}
    )
    st = runner.build_settings(base_settings, must_think, AgentOverrides())
    assert st.agents["inspector"].extra_body == {}
    custom = ModelEntry(
        id="vendor/custom",
        input_per_m=1,
        output_per_m=1,
        extra_body={"reasoning": {"effort": "low"}},
    )
    st = runner.build_settings(base_settings, custom, AgentOverrides())
    st.agents["inspector"].extra_body["reasoning"]["effort"] = "high"
    assert custom.extra_body == {"reasoning": {"effort": "low"}}


def test_build_settings_other_models_keep_shared_extra_body(
    base_settings, gemma
):
    assert gemma.extra_body is None
    st = runner.build_settings(base_settings, gemma, AgentOverrides())
    assert st.agents["inspector"].extra_body == {
        "reasoning": {"enabled": False}
    }


def test_reasoning_on_flags_models_that_do_not_disable_it(gemma):
    ov = AgentOverrides()
    thinker = ModelEntry(
        id="v/t", input_per_m=1, output_per_m=1, extra_body={}
    )
    assert not runner.reasoning_on(gemma, ov)
    assert runner.reasoning_on(thinker, ov)


def test_extra_body_for_prefers_model_over_shared(gemma):
    ov = AgentOverrides()
    assert runner._extra_body_for(gemma, ov) == ov.extra_body
    own = gemma.model_copy(update={"extra_body": {}})
    assert runner._extra_body_for(own, ov) == {}
    custom = gemma.model_copy(update={"extra_body": {"a": 1}})
    assert runner._extra_body_for(custom, ov) == {"a": 1}


def test_estimate_unchanged_for_reasoning_model(gemma):
    thinker = gemma.model_copy(update={"extra_body": {}})
    assert runner.estimate(1, [thinker], 1, AgentOverrides()) == (
        runner.estimate(1, [gemma], 1, AgentOverrides())
    )


def test_dry_run_marks_reasoning_model(capsys):
    assert run.main(["--round", "0"]) == 0
    out = capsys.readouterr().out
    lines = [ln for ln in out.splitlines() if "reasoning on" in ln]
    assert len(lines) == 1 and "anthropic/claude-sonnet-5.5" in lines[0]


def test_ok_run_numbers(fake, mid, gemma, base_settings):
    fake.script = [lambda inp: _contract(inp)]
    fake.log_rows = [(1000, 100, 0.002), (2000, 50, 0.003)]
    rec = _run(mid, gemma, base_settings)
    assert rec.status == "ok" and not rec.retried_agent
    assert not rec.rerun_transport
    assert (rec.n_calls, rec.tokens_in, rec.tokens_out) == (2, 3000, 150)
    assert rec.cost_usd == pytest.approx(0.005)
    assert rec.overall is not None and rec.recommendation
    assert set(rec.columns) == {c.value for c in ScoreColumn}
    col = rec.columns[mid.plan.competencies[0].name.value]
    assert col.assessed and col.has_evidence and not col.quote_warned
    inp, settings, lang = fake.calls[0]
    assert lang == "vi"
    assert inp.interview_id.startswith("bench-be-mid-google-gemma-4-31b-it-0-")
    assert settings.agents["inspector"].model == gemma.id


def test_quote_warned_flag(fake, mid, gemma, base_settings):
    from app.agents.inspector.domain.tools import quote_warning

    warn = "x" + quote_warning("vi")
    fake.script = [lambda inp: _contract(inp, rationale=warn, evidence="")]
    rec = _run(mid, gemma, base_settings)
    col = rec.columns[mid.plan.competencies[0].name.value]
    assert col.quote_warned and not col.has_evidence


@pytest.mark.parametrize(
    "exc, status",
    [
        (ValueError("Inspector Agent did not call finalize_scorecard()"),
         "no_finalize"),
        (LlmBudgetExceeded("cap"), "budget"),
        (LlmConfigError("no key"), "config"),
    ],
)
def test_status_classification(fake, mid, gemma, base_settings, exc, status):
    fake.script = [exc]
    rec = _run(mid, gemma, base_settings)
    assert rec.status == status
    assert rec.overall is None and rec.columns == {}
    assert len(fake.calls) == 1  # only transport is re-run


def test_other_value_error_is_not_no_finalize(fake, mid, gemma, base_settings):
    fake.script = [ValueError("something else")]
    with pytest.raises(ValueError):
        _run(mid, gemma, base_settings)


def test_transport_rerun_once(fake, mid, gemma, base_settings):
    fake.script = [LlmTransportError("x"), lambda inp: _contract(inp)]
    rec = _run(mid, gemma, base_settings)
    assert rec.status == "ok" and rec.rerun_transport is True
    assert len(fake.calls) == 2
    # the re-run keeps the same interview id, so its cost is counted
    assert fake.calls[0][0].interview_id == fake.calls[1][0].interview_id


def test_transport_twice_is_transport(fake, mid, gemma, base_settings):
    fake.script = [LlmTransportError("x"), LlmTransportError("y")]
    rec = _run(mid, gemma, base_settings)
    assert rec.status == "transport" and rec.rerun_transport is True
    assert len(fake.calls) == 2


def test_retry_detected_from_agent_log(fake, mid, gemma, base_settings):
    def with_retry(inp):
        logging.getLogger(AGENT_LOGGER).warning(
            "inspector attempt %d ended without finalize_scorecard() "
            "(%d competencies scored%s)",
            1,
            2,
            "",
        )
        return _contract(inp)

    fake.script = [with_retry, lambda inp: _contract(inp)]
    assert _run(mid, gemma, base_settings).retried_agent is True
    assert _run(mid, gemma, base_settings).retried_agent is False


def test_retry_only_attempt_one_counts(fake, mid, gemma, base_settings):
    def attempt_two_only(inp):
        logging.getLogger(AGENT_LOGGER).warning(
            "inspector attempt %d ended without finalize_scorecard() (0)", 2
        )
        raise ValueError("did not call finalize_scorecard")

    fake.script = [attempt_two_only]
    rec = _run(mid, gemma, base_settings)
    assert rec.status == "no_finalize" and rec.retried_agent is False


def test_handler_removed_after_run(fake, mid, gemma, base_settings):
    before = list(logging.getLogger(AGENT_LOGGER).handlers)
    fake.script = [ValueError("did not call finalize_scorecard")]
    _run(mid, gemma, base_settings)
    assert logging.getLogger(AGENT_LOGGER).handlers == before


def test_corrupt_log_lines_are_skipped(fake, mid, gemma, base_settings):
    Path(base_settings.log_path).write_text(
        "not json\n[1, 2]\n" + json.dumps({"interview_id": None}) + "\n"
    )
    fake.script = [lambda inp: _contract(inp)]
    fake.log_rows = [(10, 5, 0.001)]
    rec = _run(mid, gemma, base_settings)
    assert (rec.n_calls, rec.tokens_in, rec.tokens_out) == (1, 10, 5)


def test_log_read_tolerates_bad_bytes_and_non_int_tokens(
    fake, mid, gemma, base_settings
):
    good = {"interview_id": None}
    Path(base_settings.log_path).write_bytes(
        b"\xff\xfe broken\n" + json.dumps(good).encode() + b"\n"
    )
    fake.script = [lambda inp: _contract(inp)]
    fake.log_rows = [(10, 5, 0.001)]
    real = fake.evaluate

    def with_bad_rows(self, inp):
        out = real(self, inp)
        bad = {
            "interview_id": inp.interview_id,
            "input_tokens": "lots",
            "output_tokens": 3,
            "cost_usd": 0.5,
            "cost_source": "provider",
        }
        with open(self.settings.log_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(bad) + "\n")
        return out

    fake.evaluate = with_bad_rows
    try:
        rec = _run(mid, gemma, base_settings)
    finally:
        fake.evaluate = real
    assert (rec.n_calls, rec.tokens_in, rec.tokens_out) == (1, 10, 5)
    assert rec.cost_usd == pytest.approx(0.001)


def test_refused_call_is_not_counted(fake, mid, gemma, base_settings):
    fake.script = [lambda inp: _contract(inp)]
    fake.log_rows = [(1000, 100, 0.002)]
    real = fake.evaluate

    def with_refused(self, inp):
        out = real(self, inp)
        refused = {
            "interview_id": inp.interview_id,
            "input_tokens": None,
            "output_tokens": None,
            "cost_usd": 0,
            "cost_source": "none",
        }
        with open(self.settings.log_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(refused) + "\n")
        return out

    fake.evaluate = with_refused
    try:
        rec = _run(mid, gemma, base_settings)
    finally:
        fake.evaluate = real
    assert rec.n_calls == 1
    assert rec.cost_usd == pytest.approx(0.002)


def test_record_has_no_text(fake, mid, gemma, base_settings):
    fake.script = [
        lambda inp: _contract(
            inp, rationale="SECRET-RATIONALE", evidence="SECRET-QUOTE"
        )
    ]
    dumped = _run(mid, gemma, base_settings).model_dump_json()
    assert "SECRET" not in dumped
    for turn in mid.transcript.turns:
        assert turn.content not in dumped
    assert set(json.loads(dumped)) == set(RunRecord.model_fields)


def _patch_round(monkeypatch, base_settings, tmp_path):
    from app.llm.calllog import CallLogger

    logger = CallLogger(base_settings.log_path, log_content=False)
    monkeypatch.setattr(runner, "load_settings", lambda: base_settings)
    monkeypatch.setattr(runner, "shared_call_logger", lambda: logger)


def test_round_writes_each_record_as_it_finishes(
    fake, mid, gemma, other, base_settings, tmp_path, monkeypatch
):
    _patch_round(monkeypatch, base_settings, tmp_path)
    out = tmp_path / "out"
    fake.script = [lambda inp: _contract(inp)] * 4
    recs = runner.run_round(0, [mid], [gemma, other], 2, 5.0, out)
    assert len(recs) == 4 and all(r.status == "ok" for r in recs)
    lines = (out / "runs.jsonl").read_text().splitlines()
    assert len(lines) == 4
    assert {json.loads(x)["model_id"] for x in lines} == {gemma.id, other.id}
    assert sorted({r.run_idx for r in recs}) == [0, 1]


def test_round_writes_meta_with_head_and_appends(
    fake, mid, gemma, base_settings, tmp_path, monkeypatch
):
    _patch_round(monkeypatch, base_settings, tmp_path)
    state = [("abc1234", False)]
    monkeypatch.setattr(runner, "git_state", lambda: state[0])
    out = tmp_path / "out"
    fake.script = [lambda inp: _contract(inp)] * 2
    runner.run_round(0, [mid], [gemma], 1, 5.0, out)
    state[0] = ("def5678", True)
    runner.run_round(0, [mid], [gemma], 1, 5.0, out)
    meta = json.loads((out / "meta.json").read_text(encoding="utf-8"))
    assert [(e["head"], e["dirty"]) for e in meta] == [
        ("abc1234", False),
        ("def5678", True),
    ]
    assert all(e["started"] for e in meta)


def test_mock_refusal_writes_no_meta(
    fake, mid, gemma, base_settings, tmp_path, monkeypatch
):
    _patch_round(monkeypatch, base_settings, tmp_path)
    monkeypatch.setattr(runner, "get_agent_runner", lambda agent: object())
    with pytest.raises(SystemExit):
        runner.run_round(0, [mid], [gemma], 1, 5.0, tmp_path / "o")
    assert not (tmp_path / "o" / "meta.json").exists()


def test_budget_exhaustion_stops_round_and_keeps_results(
    fake, mid, gemma, other, base_settings, tmp_path, monkeypatch
):
    _patch_round(monkeypatch, base_settings, tmp_path)
    out = tmp_path / "out"
    fake.script = [lambda inp: _contract(inp), LlmBudgetExceeded("cap")]
    recs = runner.run_round(1, [mid], [gemma, other], 2, 0.5, out)
    assert [r.status for r in recs] == ["ok", "budget", "budget", "budget"]
    assert len(fake.calls) == 2  # after the cap, no more calls
    assert all(r.n_calls == 0 for r in recs[2:])
    assert len((out / "runs.jsonl").read_text().splitlines()) == 4


def test_model_without_price_is_config_error(
    fake, mid, gemma, base_settings, tmp_path, monkeypatch
):
    _patch_round(monkeypatch, base_settings, tmp_path)
    fake.script = [LlmConfigError("No price for model")]
    recs = runner.run_round(0, [mid], [gemma], 1, 1.0, tmp_path / "o")
    assert [r.status for r in recs] == ["config"]


def test_ceiling_model_runs_last_whatever_the_order(
    fake, mid, gemma, other, base_settings, tmp_path, monkeypatch
):
    _patch_round(monkeypatch, base_settings, tmp_path)
    top = ModelEntry(
        id="vendor/top", input_per_m=2.0, output_per_m=10.0, ceiling=True
    )
    fake.script = [lambda inp: _contract(inp)] * 6
    recs = runner.run_round(
        1, [mid], [top, gemma, other], 2, 5.0, tmp_path / "o"
    )
    ids = [r.model_id for r in recs]
    assert ids[-2:] == [top.id, top.id]
    assert top.id not in ids[:-2]
    used = [c[1].agents["inspector"].model for c in fake.calls]
    assert used[-2:] == [top.id, top.id]


class ValidationError(ValueError):
    """Looks like pydantic's error: its text may carry model output."""


def test_unexpected_error_aborts_with_type_name_only(
    fake, mid, gemma, other, base_settings, tmp_path, monkeypatch, capsys
):
    _patch_round(monkeypatch, base_settings, tmp_path)
    out = tmp_path / "out"
    fake.script = [
        lambda inp: _contract(inp),
        ValidationError("input_value='SECRET-TRANSCRIPT-TEXT'"),
        lambda inp: _contract(inp),
    ]
    with pytest.raises(SystemExit) as exc:
        runner.run_round(0, [mid], [gemma, other], 1, 5.0, out)
    assert exc.value.code == 1
    assert exc.value.__cause__ is None and exc.value.__suppress_context__
    seen = capsys.readouterr()
    text = seen.out + seen.err
    assert "ValidationError" in text and "SECRET" not in text
    assert f"round 0 aborted at be-mid {other.id} #0: ValidationError" in text
    assert len(fake.calls) == 2
    lines = (out / "runs.jsonl").read_text().splitlines()
    assert len(lines) == 1 and json.loads(lines[0])["model_id"] == gemma.id


def test_debug_reraises_with_traceback(
    fake, mid, gemma, base_settings, tmp_path, monkeypatch
):
    _patch_round(monkeypatch, base_settings, tmp_path)
    fake.script = [ValidationError("boom")]
    with pytest.raises(ValidationError):
        runner.run_round(
            0, [mid], [gemma], 1, 5.0, tmp_path / "o", debug=True
        )


def test_mock_mode_is_refused(
    fake, mid, gemma, base_settings, tmp_path, monkeypatch, capsys
):
    _patch_round(monkeypatch, base_settings, tmp_path)
    monkeypatch.setattr(runner, "get_agent_runner", lambda agent: object())
    fake.script = [lambda inp: _contract(inp)]
    with pytest.raises(SystemExit) as exc:
        runner.run_round(0, [mid], [gemma], 1, 5.0, tmp_path / "o")
    assert exc.value.code == 1
    assert "LLM_PROVIDER is mock: benchmark refused" in capsys.readouterr().out
    assert fake.calls == []
    assert not (tmp_path / "o" / "runs.jsonl").exists()


def test_real_mode_is_not_refused(
    fake, mid, gemma, base_settings, tmp_path, monkeypatch
):
    _patch_round(monkeypatch, base_settings, tmp_path)
    monkeypatch.setattr(runner, "get_agent_runner", lambda agent: None)
    fake.script = [lambda inp: _contract(inp)]
    recs = runner.run_round(0, [mid], [gemma], 1, 5.0, tmp_path / "o")
    assert [r.status for r in recs] == ["ok"]


def test_estimate_values(gemma):
    est = runner.estimate(1, [gemma], 1, AgentOverrides())
    assert est["likely"] == pytest.approx(15 * (6000 * 0.2 + 300 * 0.4) / 1e6)
    assert est["worst"] == pytest.approx(
        2 * 15 * (6000 * 0.2 + 4096 * 0.4) / 1e6
    )


def test_estimate_scales(gemma, other):
    one = runner.estimate(1, [gemma], 1, AgentOverrides())
    many = runner.estimate(8, [gemma, other], 3, AgentOverrides())
    two = runner.estimate(1, [other], 1, AgentOverrides())
    assert many["likely"] == pytest.approx(
        24 * (one["likely"] + two["likely"])
    )


def test_load_models_file():
    models, overrides = runner.load_models(MODELS_TOML)
    assert overrides == AgentOverrides()
    ids = [m.id for m in models]
    assert len(ids) == len(set(ids))
    assert {
        "google/gemma-4-31b-it",
        "qwen/qwen3.8-27b",
        "minimax/minimax-m3",
        "google/gemini-3.1-flash-lite",
        "qwen/qwen3-30b-a3b-instruct-2507",
    } <= set(ids)
    ceilings = [m for m in models if m.ceiling]
    assert len(ceilings) == 1 and ceilings[0].note
    assert ceilings[0].input_per_m <= 3.0
    sonnet = next(m for m in models if m.id == "anthropic/claude-sonnet-5.5")
    assert sonnet.extra_body == {}
    assert "suy luận bắt buộc" in sonnet.note
    assert all(m.extra_body is None for m in models if m is not sonnet)


def test_changed_price_vs_llm_toml_has_a_note():
    import tomllib

    cfg = Path(__file__).parents[3] / "configs" / "llm.toml"
    prices = tomllib.loads(cfg.read_text(encoding="utf-8"))["prices"]
    models, _ = runner.load_models(MODELS_TOML)
    for m in models:
        if m.id in prices:
            # llm.toml is the upper bound; a real price may differ, but
            # a model whose price rose must say so in its note.
            if (m.input_per_m, m.output_per_m) != (
                prices[m.id]["input_per_m"],
                prices[m.id]["output_per_m"],
            ):
                assert m.note


def test_dry_run_builds_no_client(monkeypatch, capsys):
    import app.orchestrator.adapters.live.inspector as live

    def boom(*a, **k):
        raise AssertionError("client must not be built in dry-run")

    monkeypatch.setattr(live, "build_metered_chat_client", boom)
    monkeypatch.setattr(runner, "LiveInspector", boom)
    monkeypatch.setattr(runner, "load_settings", boom)
    monkeypatch.setattr(runner, "shared_call_logger", boom)
    monkeypatch.setattr(runner, "run_one", boom)
    monkeypatch.setattr(run, "run_round", boom)
    assert run.main(["--round", "0"]) == 0
    out = capsys.readouterr().out
    assert "likely" in out and "worst" in out and "0.50" in out
    assert "dry-run" in out


def test_dry_run_round1_needs_models(capsys):
    assert run.main(["--round", "1"]) != 0
    assert run.main(["--round", "1", "--models", "nope/none"]) != 0


def test_dry_run_round1_output(capsys):
    assert run.main(["--round", "1", "--models", "google/gemma-4-31b-it"]) == 0
    out = capsys.readouterr().out
    assert "8.00" in out and "27" in out  # cap, 9 sessions x 3 runs


def test_cli_run_calls_run_round(monkeypatch, capsys, tmp_path):
    seen = {}
    custom = AgentOverrides(max_tokens=1234, timeout_s=7)
    real_load = run.load_models

    def load_custom(path):
        models, _ = real_load(path)
        return models, custom

    def fake_round(
        round_no, sessions, models, repeats, cap_usd, out_dir,
        overrides=None, debug=False,
    ):
        seen.update(
            r=round_no, n=len(sessions), m=len(models), rep=repeats,
            cap=cap_usd, ov=overrides, dbg=debug,
        )
        return []

    monkeypatch.setattr(run, "load_models", load_custom)
    monkeypatch.setattr(run, "run_round", fake_round)
    monkeypatch.setattr(run, "OUT_ROOT", tmp_path)
    assert run.main(["--round", "0", "--run", "--cap", "0.25"]) == 0
    assert seen["r"] == 0 and seen["n"] == 1 and seen["rep"] == 1
    assert seen["cap"] == 0.25 and seen["m"] >= 6
    assert seen["ov"] is custom and seen["dbg"] is False
    assert run.main(["--round", "0", "--run", "--debug"]) == 0
    assert seen["dbg"] is True


def test_models_check_rows():
    models = [
        ModelEntry(id="a/yes", input_per_m=0.2, output_per_m=0.4),
        ModelEntry(id="a/missing", input_per_m=1, output_per_m=1),
    ]
    payload = {
        "data": [
            {
                "id": "a/yes",
                "pricing": {"prompt": "0.0000002", "completion": "0.0000004"},
                "supported_parameters": ["tools", "reasoning", "max_tokens"],
            }
        ]
    }
    rows = models_check.check(models, payload)
    yes, missing = rows
    assert yes.exists and yes.tools and yes.reasoning
    assert yes.input_per_m == pytest.approx(0.2)
    assert yes.output_per_m == pytest.approx(0.4)
    assert not missing.exists and missing.input_per_m is None
    text = models_check.format_row(missing)
    assert "a/missing" in text


def test_models_check_sends_no_key(monkeypatch):
    seen = {}

    class Resp:
        def raise_for_status(self):
            pass

        def json(self):
            return {"data": []}

    def fake_get(url, **kw):
        seen["url"], seen["kw"] = url, kw
        return Resp()

    monkeypatch.setattr(models_check.httpx, "get", fake_get)
    models_check.fetch_models()
    assert seen["url"] == "https://openrouter.ai/api/v1/models"
    assert "headers" not in seen["kw"] or not any(
        "auth" in k.lower() for k in seen["kw"]["headers"]
    )


def test_foreign_letters_counts_other_scripts_only(mid):
    inp = runner.to_inspector_input(mid)
    clean = _contract(inp, rationale="Ứng viên hiểu rõ đặc điểm của FastAPI.")
    assert runner.foreign_letters(clean) == 0
    mixed = _contract(inp, rationale="Ứng viênแสดง hiểu 达 демо")
    n = len(inp.plan.competencies)
    assert runner.foreign_letters(mixed) == n * (4 + 1 + 4)


def test_foreign_letters_ignores_candidate_quotes(mid):
    inp = runner.to_inspector_input(mid)
    c = _contract(inp, rationale="ok", evidence="达")
    assert runner.foreign_letters(c) == 0


def test_run_records_foreign_chars(fake, mid, gemma, base_settings):
    fake.script = [lambda inp: _contract(inp, rationale="xin chào 概念")]
    rec = _run(mid, gemma, base_settings)
    assert rec.foreign_chars == 2 * len(mid.plan.competencies)


def test_failed_run_has_no_foreign_count(fake, mid, gemma, base_settings):
    fake.script = [LlmConfigError("no key")]
    assert _run(mid, gemma, base_settings).foreign_chars is None


def test_foreign_letters_cover_every_model_written_field(mid):
    inp = runner.to_inspector_input(mid)
    c = _contract(inp, rationale="a概", evidence="漢字")
    sc = c.scorecard.model_copy(
        update={
            "headline": "д",
            "summary": "แ",
            "strengths": ["한"],
            "concerns": ["ア"],
            "red_flags": ["ث"],
            "next_steps": "ש",
        }
    )
    c = c.model_copy(update={"scorecard": sc})
    n = len(inp.plan.competencies)
    assert runner.foreign_letters(c) == 6 + n


def test_foreign_letters_ignore_nfd_vietnamese_and_symbols(mid):
    import unicodedata

    inp = runner.to_inspector_input(mid)
    nfd = unicodedata.normalize("NFD", "Ứng viên trả lời đúng, rõ ràng.")
    harmless = "độ trễ 5µs, lần thứ 2º, Δ = π·r², α/β, ＡＢ, ʼ, ⁿ, ℓ"
    for text in (nfd, harmless):
        assert runner.foreign_letters(_contract(inp, rationale=text)) == 0
