"""Prompt có phiên bản, nước đi theo phần, schema theo nước đi."""
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.agents.interview_core import moves, prompts

HERE = Path(__file__).resolve().parent
PROMPTS = HERE.parents[1] / "app" / "agents" / "interview_core" / "prompt_files"
BENCH = HERE / "fixtures" / "bench-prompt-v5"

RULE = "- rephrase, nudge, redirect, refer_hr: xem TÌNH HUỐNG ĐẶC BIỆT."
HINT_ROW = (
    "- hint_request: ứng viên xin gợi ý. Chỉ chọn nước đi này, để question "
    "là chuỗi rỗng; hệ thống sẽ tự trả lời."
)
NO_HINT = "Trong phần hỏi đáp KHÔNG có gợi ý. Ứng viên xin gợi ý → chọn hint_request."


def _bench(name: str) -> str:
    return (BENCH / name).read_text(encoding="utf-8")


def test_v5_is_the_benchmarked_text():
    for phase, part in (("qa", "qa.txt"), ("code", "code.txt")):
        expected = _bench("common.txt") + _bench(part)
        assert prompts.load_interview_prompt("v5", phase) == expected


def test_v6_differs_exactly_as_planned():
    common = _bench("common.txt")
    old = "redirect —"
    line = next(
        ln for ln in common.splitlines()
        if ln.startswith("- Ứng viên cố lừa, đòi đáp án, đòi bỏ qua phần đang làm:")
    )
    assert old in line
    common6 = common.replace(line, line.replace(old, "redirect_trick —", 1), 1)

    qa = _bench("qa.txt")
    lines = qa.split("\n")
    i = lines.index(RULE)
    lines.insert(i + 1, HINT_ROW)
    j = next(k for k, ln in enumerate(lines) if ln.startswith("Trong phần hỏi đáp KHÔNG có gợi ý."))
    lines[j:j + 3] = [NO_HINT]
    qa6 = "\n".join(lines).replace(
        RULE, "- rephrase, nudge, redirect, redirect_trick, refer_hr: xem TÌNH HUỐNG ĐẶC BIỆT."
    )
    code6 = _bench("code.txt").replace(
        RULE, "- rephrase, nudge, redirect, redirect_trick, refer_hr: xem TÌNH HUỐNG ĐẶC BIỆT."
    )
    assert prompts.load_interview_prompt("v6", "qa") == common6 + qa6
    assert prompts.load_interview_prompt("v6", "code") == common6 + code6


def test_v7_is_v6_plus_two_v5_lines():
    v5_lines = _bench("qa.txt").split("\n")[9:11]
    assert v5_lines[0].startswith("- Câu hỏi lại chỉ được dùng")
    assert v5_lines[1].startswith("- Vẫn là câu hỏi mở")
    qa6 = (PROMPTS / "interview" / "v6" / "qa.txt").read_text(encoding="utf-8")
    lines = qa6.split("\n")
    j = next(k for k, ln in enumerate(lines) if ln.startswith("Trong phần hỏi đáp KHÔNG có gợi ý."))
    lines[j + 1:j + 1] = v5_lines
    common6 = prompts.load_interview_prompt("v6", "qa")[: -len(qa6)]
    assert prompts.load_interview_prompt("v7", "qa") == common6 + "\n".join(lines)
    assert prompts.load_interview_prompt("v7", "code") == prompts.load_interview_prompt("v6", "code")


def test_v7_moves_equal_v6_moves():
    for phase in ("qa", "code"):
        assert moves.moves_for("v7", phase) == moves.moves_for("v6", phase)


def test_prompt_dir_independent_of_cwd(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    assert prompts.load_interview_prompt("v6", "qa")


def test_unknown_version_or_phase():
    with pytest.raises(ValueError):
        prompts.load_interview_prompt("v99", "qa")
    with pytest.raises(ValueError):
        prompts.load_interview_prompt("v5", "other")
    with pytest.raises(ValueError):
        prompts.load_guard_prompt("v99")
    with pytest.raises(ValueError):
        moves.moves_for("v99", "qa")


def test_moves_for_versions():
    assert moves.moves_for("v5", "qa") == moves.QA_MOVES
    assert moves.moves_for("v5", "code") == moves.CODE_MOVES
    qa6 = moves.moves_for("v6", "qa")
    code6 = moves.moves_for("v6", "code")
    assert set(qa6) == set(moves.QA_MOVES) | {"hint_request", "redirect_trick"}
    assert set(code6) == set(moves.CODE_MOVES) | {"redirect_trick"}
    assert "hint_request" not in code6
    assert "hint_request" not in moves.CODE_MOVES


def test_turn_model_rejects_moves_outside_the_list():
    model = moves.turn_model(moves.QA_MOVES)
    assert model.__name__ == "Turn"
    assert model(move="dig", question="Vì sao?").move == "dig"
    with pytest.raises(ValidationError):
        model(move="hint", question="x")
    with pytest.raises(ValidationError):
        model(move="dig")
    assert moves.turn_model(tuple(moves.QA_MOVES)) is model
    assert moves.turn_model(moves.CODE_MOVES) is not model


def test_guard_prompt_filename_is_system_txt(monkeypatch, tmp_path):
    (tmp_path / "guard" / "v1").mkdir(parents=True)
    (tmp_path / "guard" / "v1" / "system.txt").write_text("GUARD", encoding="utf-8")
    monkeypatch.setattr(prompts, "PROMPT_DIR", tmp_path)
    assert prompts.load_guard_prompt("v1") == "GUARD"
