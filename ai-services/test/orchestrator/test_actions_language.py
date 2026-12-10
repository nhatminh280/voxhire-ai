"""R2: the worker actions the Orchestrator builds from an FSM trace (part intros, the failure line) are spoken in the
session language; a Vietnamese session (and a v1 one) keeps the Vietnamese text unchanged."""

import pytest
from langgraph.checkpoint.memory import MemorySaver

from app.orchestrator.actions import FAILED_LINE, FAILED_LINE_EN, actions_from_trace, intro_line
from app.orchestrator.adapters.mock import mock_ports
from app.orchestrator.store.sessions import SessionStore
from app.text_vi import has_vietnamese_marks
from test.orchestrator.factories import V2_T0, FakeClock, make_spec

JOINED = {"type": "candidate_joined"}
PRECHECK = {"type": "precheck_result", "passed": True, "consent": True}


def _failed_trace():
    return [{"event": {"type": "agent_failed"}, "from": "in_qa", "to": "failed", "rejected": None, "effects": []}]


@pytest.mark.parametrize("phase", ["qa", "coding", "project"])
def test_english_intro_has_no_vietnamese_marks(phase):
    line = intro_line(phase, 2, 25, "en")
    assert line and "2" in line and "25" in line and not has_vietnamese_marks(line)


def test_english_intro_wording():
    assert intro_line("qa", 2, 25, "en") == "The questions part has 2 questions and takes about 25 minutes."
    assert intro_line("coding", 1, 1, "en") == (
        "Now the coding part: 1 problem in 1 minute. The problem statement is on your screen.")


def test_vietnamese_intro_is_unchanged():
    assert intro_line("qa", 5, 12) == intro_line("qa", 5, 12, "vi") == "Phần hỏi đáp có 5 câu, trong khoảng 12 phút."
    assert intro_line("coding", 1, 15, "vi") == (
        "Bây giờ là phần làm bài: 1 bài trong 15 phút. Đề đã hiện trên màn hình.")
    assert intro_line("quiz", 8, 10, "en") is None and intro_line("nope", 1, 1, "en") is None


def test_failed_line_follows_the_language():
    assert actions_from_trace(_failed_trace(), language="en") == [{"say": FAILED_LINE_EN}, {"end": True}]
    assert actions_from_trace(_failed_trace()) == [{"say": FAILED_LINE}, {"end": True}]
    assert not has_vietnamese_marks(FAILED_LINE_EN)
    assert FAILED_LINE == ("Xin lỗi, hệ thống đang gặp sự cố nên buổi phỏng vấn phải dừng tại đây. "
                           "Cảm ơn bạn đã tham gia.")


async def _first_says(lang: str, tmp_path) -> list[str]:
    """Join + device check of a screening/ai session in ``lang`` through the real store: the lines the worker
    gets."""
    store = SessionStore(mock_ports, MemorySaver(), FakeClock(V2_T0), report_dir=tmp_path)
    spec = make_spec(language=lang)
    await store.create_v2(spec)
    await store.send(spec.session_id, JOINED)
    await store.send(spec.session_id, PRECHECK)  # a backend event: its actions wait in the outbox
    view = await store.send(spec.session_id, {"type": "tick"}, caller="worker")  # the worker takes the outbox
    return [a["say"] for a in view.actions if "say" in a]


async def test_english_session_intro_is_english(tmp_path):
    says = await _first_says("en", tmp_path)
    assert says and not any(has_vietnamese_marks(s) for s in says)
    assert intro_line("qa", 2, 25, "en") in says


async def test_vietnamese_session_intro_is_unchanged(tmp_path):
    assert "Phần hỏi đáp có 2 câu, trong khoảng 25 phút." in await _first_says("vi", tmp_path)
