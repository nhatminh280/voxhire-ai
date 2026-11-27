"""v2 room layer (plan 2b, task 3): worker identity ``agent-<session_id>``, HR-only messages by identity prefix (F3),
the worker mode helper (F12) and the ``request_fnc`` that accepts a v2 job under that identity."""

import asyncio
import json
import logging

import pytest

from app.agents.interview.v2 import room_v2
from app.agents.interview.v2.room_v2 import (
    HR_TAB_MAX,
    HrMirrorV2,
    WorkerMode,
    accept_job,
    agent_identity,
    candidate_identity,
    hr_identities,
    hr_prefix,
    is_hr,
    is_interviewer,
    iv_prefix,
    mode_of,
    publish_to_hr,
)
from test.interview.unit.test_orchestrator_driver_v2 import V2Rig


class FakeLocal:
    def __init__(self, fail: bool = False) -> None:
        self.sent: list[dict] = []
        self.fail = fail

    async def publish_data(self, payload, **kwargs) -> None:
        if self.fail:
            raise RuntimeError("secret detail")
        self.sent.append({"payload": payload, **kwargs})


class FakeRoom:
    """``remote_participants`` is a dict identity -> participant, like livekit's ``rtc.Room``."""

    def __init__(self, identities=(), fail: bool = False) -> None:
        self.remote_participants = {i: object() for i in identities}
        self.local_participant = FakeLocal(fail)

    @property
    def sent(self) -> list[dict]:
        return self.local_participant.sent


FIXED_S1 = [f"hr-s1-{n}" for n in range(1, HR_TAB_MAX + 1)]


def test_identities_and_prefixes():
    assert agent_identity("s1") == "agent-s1"
    assert candidate_identity("s1") == "candidate-s1"
    assert hr_prefix("s1") == "hr-s1-" and iv_prefix("s1") == "iv-s1-"
    assert is_hr("hr-s1-2", "s1") and not is_hr("hr-s10-1", "s1") and not is_hr("hr-s1", "s1")
    assert not is_hr("iv-s1-1", "s1") and not is_hr("candidate-s1", "s1") and not is_hr("agent-s1", "s1")
    assert is_interviewer("iv-s1-1", "s1") and is_interviewer("hr-s1-3", "s1")
    assert not is_interviewer("iv-s2-1", "s1") and not is_interviewer("candidate-s1", "s1")
    assert not is_interviewer("agent-s1", "s1") and not is_interviewer("hr-s10-1", "s1")


async def test_hr_fanout_targets_only_the_hr_prefix():  # Review Focus 5 (+ F3: the fixed list is always included)
    room = FakeRoom(["hr-s1-1", "hr-s1-2", "iv-s1-1", "candidate-s1", "hr-s10-1", "agent-s1"])
    assert await publish_to_hr(room, "s1", "{}") == len(FIXED_S1)
    dest = room.sent[0]["destination_identities"]
    assert dest == sorted(FIXED_S1)
    assert not any(d.startswith(("iv-", "candidate-", "agent-", "hr-s10-")) for d in dest)
    assert room.sent[0]["payload"] == "{}" and room.sent[0]["reliable"] is True


async def test_hidden_hr_is_reached_without_being_listed():  # F3: hidden tokens are absent from remote_participants
    room = FakeRoom(["candidate-s1"])
    assert hr_identities(room, "s1") == FIXED_S1
    assert await publish_to_hr(room, "s1", "{}") == len(FIXED_S1)
    assert room.sent[0]["destination_identities"] == FIXED_S1


async def test_discovered_hr_beyond_the_fixed_list_is_added_once():
    room = FakeRoom(["hr-s1-3", "hr-s1-7", "iv-s1-7"])
    got = hr_identities(room, "s1")
    assert got == sorted(set(FIXED_S1) | {"hr-s1-7"})
    assert len(got) == len(set(got))


async def test_publish_to_hr_failure_is_only_logged_and_returns_zero(caplog):
    room = FakeRoom(fail=True)
    with caplog.at_level(logging.INFO):
        assert await publish_to_hr(room, "s1", "{}") == 0
    assert "secret detail" not in caplog.text and "RuntimeError" in caplog.text


# ---------- the mode helper ----------

MODE_TABLE = [
    ({"session_type": "oa", "mode": None}, WorkerMode.oa),
    ({"session_type": "oa"}, WorkerMode.oa),
    ({"session_type": "screening", "mode": "ai"}, WorkerMode.screening_ai),
    ({"session_type": "screening", "mode": "quan_sat"}, WorkerMode.screening_observe),
    ({"session_type": "human", "mode": "quan_sat"}, WorkerMode.human_observe),
]


@pytest.mark.parametrize("view,mode", MODE_TABLE)
def test_mode_of(view, mode):
    assert mode_of(view) is mode


@pytest.mark.parametrize("view", [
    {}, {"session_type": "oa", "mode": "ai"}, {"session_type": "screening"}, {"session_type": "screening", "mode": None},
    {"session_type": "human", "mode": "ai"}, {"session_type": "human"}, {"session_type": "x", "mode": "ai"},
    {"session_type": "screening", "mode": "nope"},
])
def test_mode_of_unknown_combination_raises(view):
    with pytest.raises(ValueError):
        mode_of(view)


def test_only_screening_ai_is_not_silent():
    assert {m: m.silent for m in WorkerMode} == {
        WorkerMode.oa: True, WorkerMode.screening_ai: False,
        WorkerMode.screening_observe: True, WorkerMode.human_observe: True,
    }
    assert WorkerMode("oa") is WorkerMode.oa and WorkerMode.oa == "oa"


@pytest.mark.parametrize("view,mode", MODE_TABLE)
def test_driver_silent_rule_agrees_with_worker_mode(view, mode):  # F12: the rule exists twice; this pins them together
    rig = V2Rig()
    rig.driver.set_mode(view)
    assert rig.driver.silent is mode_of(view).silent


# ---------- the HR mirror ----------

async def _settle() -> None:
    for _ in range(5):
        await asyncio.sleep(0)


async def test_mirror_v2_sends_hr_questions_only_and_never_progress():
    room = FakeRoom(["hr-s1-1", "candidate-s1"])
    mirror = HrMirrorV2(room, "s1")
    items = [{"id": "q1", "text": "How was it?"}]
    mirror.on_view({"progress": {"part": "qa", "n": 1}, "hr_questions": items})
    await _settle()
    assert len(room.sent) == 1
    msg = json.loads(room.sent[0]["payload"])
    assert msg == {"type": "ui:hr_questions", "items": items}
    assert room.sent[0]["destination_identities"] == FIXED_S1
    assert all("ui:progress" not in s["payload"] for s in room.sent)

    mirror.on_view({"progress": {"part": "qa", "n": 2}, "hr_questions": items})  # no change -> nothing new
    await _settle()
    assert len(room.sent) == 1

    mirror.on_view({"hr_questions": []})  # emptied queue is a change: HR must see it
    await _settle()
    assert len(room.sent) == 2 and json.loads(room.sent[1]["payload"])["items"] == []


async def test_mirror_v2_republish_repeats_the_last_questions_to_hr_only():
    room = FakeRoom()
    mirror = HrMirrorV2(room, "s1")
    mirror.republish()
    await _settle()
    assert room.sent == []  # nothing known yet
    mirror.on_view({"hr_questions": [{"id": "q1"}]})
    await _settle()
    mirror.republish()
    await _settle()
    assert len(room.sent) == 2
    assert all(s["destination_identities"] == FIXED_S1 for s in room.sent)
    assert all(json.loads(s["payload"])["type"] == "ui:hr_questions" for s in room.sent)


# ---------- request_fnc ----------

class FakeJob:
    def __init__(self, metadata) -> None:
        self.metadata = metadata


class FakeRequest:
    def __init__(self, metadata) -> None:
        self.job = FakeJob(metadata)
        self.accepted: list[dict] = []

    async def accept(self, **kwargs) -> None:
        self.accepted.append(kwargs)


async def test_accept_job_v2_uses_agent_session_identity(monkeypatch):
    monkeypatch.setattr(room_v2.settings, "orchestrator_contract", "v2")
    req = FakeRequest(json.dumps({"session_id": "5b0c-e1.A_1"}))
    await accept_job(req)
    assert req.accepted == [{"identity": "agent-5b0c-e1.A_1", "name": "AI"}]


@pytest.mark.parametrize("contract,metadata", [
    ("", json.dumps({"session_id": "s1"})),
    ("v1", json.dumps({"session_id": "s1"})),
    ("v2", json.dumps({"session_id": "../x"})),
    ("v2", json.dumps({"session_id": ""})),
    ("v2", json.dumps({"session_id": "-lead"})),
    ("v2", json.dumps({"session_id": "a" * 129})),
    ("v2", json.dumps({"session_id": 5})),
    ("v2", json.dumps({"interview_id": "s1"})),
    ("v2", json.dumps(["s1"])),
    ("v2", "not json"),
    ("v2", ""),
    ("v2", None),
])
async def test_accept_job_v1_or_bad_id_uses_the_default(monkeypatch, contract, metadata):
    monkeypatch.setattr(room_v2.settings, "orchestrator_contract", contract)
    req = FakeRequest(metadata)
    await accept_job(req)
    assert req.accepted == [{}]  # accept() with no arguments, exactly the livekit default


def test_the_worker_registers_accept_job_as_request_fnc():
    import re
    from pathlib import Path

    src = (Path(__file__).parents[3] / "app/agents/interview/agent.py").read_text()
    assert re.search(r"WorkerOptions\([^)]*request_fnc=accept_job", src, re.S)
