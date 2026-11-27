"""Manual mode uses the same FSM and mocks; a saved session replays exactly (§8b)."""

from app.orchestrator.adapters.mock import mock_ports
from app.contracts import InterviewState as S, SeniorityLevel, Variant
from app.orchestrator.store.graph import Session
from app.orchestrator.manual import ManualConsole, manual_request
from app.orchestrator.run import main
from app.orchestrator.scenario import Driver, load_scenario, run_scenario


def _console(variant=Variant.V3, level=SeniorityLevel.intern):
    out: list[str] = []
    request = manual_request(level)
    driver = Driver(Session.create("m-1", request, variant, mock_ports()), clock=request.scheduled_at - 1)
    return ManualConsole(driver, request, variant, out.append), driver, out


def test_commands_drive_a_session_into_the_qa():
    console, d, _ = _console()
    for line in ["vao", "kiem_dat", "tl 1 A", "nop"]:
        assert console.handle(line)
    assert d.ctx.state == S.in_qa and d.ctx.quiz_result.correct == 1


def test_an_illegal_command_is_refused_and_explained():
    console, d, out = _console()
    console.handle("nop")
    assert d.ctx.state == S.scheduled and any("TỪ CHỐI" in line for line in out)


def test_bad_arguments_and_unknown_commands_do_not_crash():
    console, d, out = _console()
    for line in ["tl", "tl x Z", "chay 5", "bay_len", "hr ngu", "noi 'chưa đóng"]:
        assert console.handle(line)
    assert d.ctx.state == S.scheduled and len(d.sent) == 0


def test_fast_forward_fires_the_no_show_rule():
    console, d, _ = _console()
    console.handle("tua 6")
    assert d.ctx.state == S.canceled


def test_quit_returns_false():
    console, _, _ = _console()
    assert console.handle("thoat") is False


def test_a_saved_session_replays_exactly(tmp_path):
    console, d, _ = _console()
    script = [
        "vao", "kiem_dat", "tl 1 A", "tl 2 B", "nop",
        "noi 'thêm index'", "noi 'Em sẽ xem kế hoạch thực thi trước'",
        "tua 10", "noi 'Em nghĩ vậy là đủ'", "tua 0.1",  # R5: coding opens on the tick after the last answer
        "code 'def solution(): return 1'", "chay 1/3", "nop", "noi 'O(n)'",
        "tin_hieu tab_switch",
    ]
    for line in script:
        console.handle(line)
    path = tmp_path / "phien.json"
    console.handle(f"luu {path}")
    replay = run_scenario(load_scenario(path)).ctx
    live = d.ctx

    def questions(ctx):
        return [q.model_dump(exclude={"interview_id"}) for q in ctx.question_log]

    assert replay.state == live.state == S.in_coding
    assert replay.transcript.turns == live.transcript.turns
    assert questions(replay) == questions(live) and replay.signals == live.signals


def test_cli_manual_mode_reads_commands(monkeypatch, capsys):
    lines = iter(["vao", "kiem_dat", "trang_thai", "thoat"])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(lines))
    assert main(["--manual", "--level", "intern"]) == 0
    out = capsys.readouterr().out
    assert "precheck → in_quiz" in out and "Gõ 'giup'" in out


def test_time_only_moves_forward():
    console, d, out = _console()
    for line in ["tua -5", "tua 0", "tua inf", "tua nan", "tua 1e307", "hr hen_lai nan", "hr hen_lai -100"]:
        assert console.handle(line)
    assert d.ctx.state == S.scheduled and len(d.sent) == 0


def test_ctrl_c_keeps_the_session(capsys):
    from app.orchestrator.manual import run_manual
    inputs = iter([KeyboardInterrupt, "vao", "thoat"])

    def read(_prompt):
        item = next(inputs)
        if item is KeyboardInterrupt:
            raise KeyboardInterrupt
        return item

    lines: list[str] = []
    assert run_manual(SeniorityLevel.intern, Variant.V3, input_fn=read, out=lines.append) == 0
    assert any("Ctrl+C" in line for line in lines) and any("precheck" in line for line in lines)
