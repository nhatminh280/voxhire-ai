"""Speaker-labelled transcript of a human-led call (SOW-13 §5.4).

``merge`` is pure; ``build`` runs against the test Postgres (fresh schema
per test via ``app_client``) with ai-services and S3 faked.
"""

import uuid

import pytest

from app.common.enums import InterviewStatus
from app.databases.session import SessionLocal
from app.models.interview import Interview
from app.models.recording import SessionRecording
from app.models.session import InterviewSession
from app.services import transcript_service
from app.services.transcript_service import merge

T0 = 1_763_200_000.0


def _part(speaker, started_at, segments, name=None) -> dict:
    return {"speaker": speaker, "display_name": name, "started_at": started_at,
            "segments": segments}


def test_every_speaker_lands_on_one_server_clock():
    parts = [
        _part("interviewer", T0 + 2.0, [{"start": 0.0, "end": 3.0, "text": "Tell me about hashing."}],
              name="Lan"),
        _part("candidate", T0, [{"start": 6.0, "end": 9.5, "text": " A hash map... "},
                                {"start": 1.0, "end": 1.5, "text": "Hi!"}]),
    ]
    assert merge(parts, candidate_name="Minh") == [
        {"speaker": "candidate", "name": "Minh", "t": T0 + 1.0, "start_s": 1.0, "end_s": 1.5,
         "text": "Hi!"},
        {"speaker": "interviewer", "name": "Lan", "t": T0 + 2.0, "start_s": 2.0, "end_s": 5.0,
         "text": "Tell me about hashing."},
        {"speaker": "candidate", "name": "Minh", "t": T0 + 6.0, "start_s": 6.0, "end_s": 9.5,
         "text": "A hash map..."},
    ]


def test_names_fall_back_and_empty_or_untimed_lines_are_dropped():
    parts = [
        _part("interviewer", T0 + 5, [{"start": 0, "end": 1, "text": "Next one."},
                                      {"start": 1, "end": 2, "text": "  "}]),
        _part("candidate", T0, [{"start": 0, "end": 0.5, "text": "OK"}]),
        _part("candidate", None, [{"start": 0, "end": 1, "text": "no clock"}]),
        _part("candidate", T0 - 10, None),  # not transcribed: still the time origin
    ]
    lines = merge(parts)
    assert [(ln["name"], ln["start_s"], ln["text"]) for ln in lines] == [
        ("Candidate", 10.0, "OK"), ("Interviewer", 15.0, "Next one.")]
    assert merge([]) == []


# ---------- build (Postgres) ----------


@pytest.fixture
async def call(app_client):
    """A human-led session of a case, in progress, and its id."""
    async with SessionLocal() as db:
        case = Interview(jd_text="JD", candidate_name="Minh", language="vi")
        case.primary_session.status = InterviewStatus.COMPLETED
        db.add(case)
        await db.flush()
        session = InterviewSession(
            interview_id=case.id, order=2, type="technical", mode="human_led",
            status=InterviewStatus.EVALUATING,
        )
        db.add(session)
        await db.commit()
        return session.id


async def _add_part(sid, *, speaker="candidate", kind="audio", status="ready", started_at=T0,
                    name=None, segments=None) -> uuid.UUID:
    pid = uuid.uuid4()
    async with SessionLocal() as db:
        db.add(SessionRecording(
            id=pid, session_id=sid, kind=kind, speaker=speaker, display_name=name,
            key=f"{sid}/rec/{pid}.webm" if status == "ready" else None, status=status,
            started_at=started_at, segments=segments,
        ))
        await db.commit()
    return pid


class FakeStt:
    """ai-services + S3 stand-in: segments per object key; records every call."""

    def __init__(self, by_key: dict | None = None, failing: set | None = None):
        self.by_key = by_key or {}
        self.failing = failing or set()
        self.calls: list[tuple[str, str]] = []

    async def read(self, key):
        return key.encode()

    async def transcribe(self, audio, key, language):
        self.calls.append((key, language))
        if key in self.failing:
            raise RuntimeError("ai-services down")
        return self.by_key.get(key, [{"start": 0.0, "end": 1.0, "text": f"said {key[-9:]}"}])


@pytest.fixture
def stt(monkeypatch):
    fake = FakeStt()
    monkeypatch.setattr(transcript_service, "_read", fake.read)
    monkeypatch.setattr(transcript_service, "_transcribe", fake.transcribe)
    monkeypatch.setattr(transcript_service, "ATTEMPTS_BACKOFF_S", (0.0,))

    async def no_wait(_s):
        return None

    monkeypatch.setattr(transcript_service, "_sleep", no_wait)
    return fake


async def _get(model, key):
    async with SessionLocal() as db:
        return await db.get(model, key)


async def test_the_ready_audio_parts_are_transcribed_stored_and_merged(call, stt):
    cand = await _add_part(call, speaker="candidate", started_at=T0)
    lan = await _add_part(call, speaker="interviewer", started_at=T0 + 2, name="Lan")
    await _add_part(call, kind="video", started_at=T0 - 30)  # the camera part: not transcribed
    stt.by_key = {
        f"{call}/rec/{cand}.webm": [{"start": 4.0, "end": 6.0, "text": "Dạ, em chào anh."}],
        f"{call}/rec/{lan}.webm": [{"start": 0.0, "end": 1.5, "text": "Chào em."}],
    }

    lines = await transcript_service.build(call)

    assert [(ln["speaker"], ln["name"], ln["start_s"], ln["text"]) for ln in lines] == [
        ("interviewer", "Lan", 2.0, "Chào em."), ("candidate", "Minh", 4.0, "Dạ, em chào anh.")]
    assert sorted(lang for _key, lang in stt.calls) == ["vi", "vi"]
    assert (await _get(InterviewSession, call)).transcript == lines
    assert (await _get(SessionRecording, cand)).segments == stt.by_key[f"{call}/rec/{cand}.webm"]


async def test_the_build_waits_for_a_part_still_uploading(call, stt, monkeypatch):
    late = await _add_part(call, status="recording", started_at=T0)
    polls = []

    async def upload_lands(_s):
        polls.append(_s)
        async with SessionLocal() as db:
            row = await db.get(SessionRecording, late)
            row.status, row.key = "ready", f"{call}/rec/{late}.webm"
            await db.commit()

    monkeypatch.setattr(transcript_service, "_sleep", upload_lands)
    lines = await transcript_service.build(call)
    assert len(polls) == 1 and [ln["text"] for ln in lines] == [f"said {str(late)[-4:]}.webm"]


async def test_unfinished_and_failing_parts_are_left_out(call, stt, monkeypatch):
    monkeypatch.setattr(transcript_service, "WAIT_FOR_UPLOADS_S", 0.0)
    await _add_part(call, status="recording")
    bad = await _add_part(call, speaker="interviewer", started_at=T0 - 5)
    good = await _add_part(call, started_at=T0)
    stt.failing = {f"{call}/rec/{bad}.webm"}

    lines = await transcript_service.build(call)

    assert [(ln["speaker"], ln["start_s"]) for ln in lines] == [("candidate", 5.0)]
    assert len([k for k, _ in stt.calls if k.endswith(f"{bad}.webm")]) == 2  # tried, retried
    assert (await _get(SessionRecording, bad)).segments is None
    assert (await _get(SessionRecording, good)).segments is not None


async def test_stored_segments_are_reused_and_nothing_to_transcribe_is_none(call, stt):
    assert await transcript_service.build(call) is None  # no audio part at all
    await _add_part(call, segments=[{"start": 1.0, "end": 2.0, "text": "cached"}])
    lines = await transcript_service.build(call)
    assert stt.calls == [] and [ln["text"] for ln in lines] == ["cached"]


async def test_a_build_where_every_part_fails_keeps_the_session_as_it_was(call, stt):
    only = await _add_part(call)
    stt.failing = {f"{call}/rec/{only}.webm"}
    assert await transcript_service.build(call) is None
    assert (await _get(InterviewSession, call)).transcript is None


async def test_the_build_never_raises(monkeypatch):
    async def broken(_sid):
        raise RuntimeError("database down")

    monkeypatch.setattr(transcript_service, "_build", broken)
    assert await transcript_service.build(uuid.uuid4()) is None
