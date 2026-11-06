"""Every scenario file meets its expectations (§8); the command line works."""

from pathlib import Path

import pytest

from app.contracts import Variant
from app.orchestrator.run import main
from app.orchestrator.scenario import check_expectations, load_scenario, run_scenario

SCENARIOS = sorted((Path(__file__).resolve().parents[2] / "scenarios").glob("*.json"))


def test_there_are_twenty_four_scenarios():
    assert len(SCENARIOS) == 24


@pytest.mark.parametrize("path", SCENARIOS, ids=lambda p: p.stem)
def test_scenario_meets_its_expectations(path):
    scn = load_scenario(path)
    for variant in scn.variants():
        d = run_scenario(scn, variant=variant)
        assert check_expectations(d.ctx, scn.expectations_for(variant), d.trace) == [], f"{path.stem}/{variant.value}"


def test_cli_runs_one_scenario(capsys):
    assert main([str(SCENARIOS[0]), "--variant", "V3"]) == 0
    out = capsys.readouterr().out
    assert "scheduled → precheck" in out and "ĐẠT" in out


def test_cli_runs_all_scenarios_quietly(capsys):
    assert main(["--all"]) == 0
    assert capsys.readouterr().out.count("ĐẠT") == 26  # 24 files + 2 extra variants of file 13


def test_cli_reports_a_broken_scenario_file(tmp_path, capsys):
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    assert main([str(bad)]) == 2
    assert "Không đọc được kịch bản" in capsys.readouterr().err


def test_unknown_expectation_is_reported():
    scn = load_scenario(SCENARIOS[3])  # no-show: shortest run
    assert check_expectations(run_scenario(scn).ctx, {"colour": "red"}) == ["unknown expectation 'colour'"]


def test_trace_keys_need_the_trace():
    d = run_scenario(load_scenario(SCENARIOS[3]))  # no-show: shortest run
    assert check_expectations(d.ctx, {"hr_notices": ["scheduled", "canceled"]}) == ["hr_notices: needs the trace"]
    assert check_expectations(d.ctx, {"hr_notices": ["scheduled", "canceled"]}, d.trace) == []
