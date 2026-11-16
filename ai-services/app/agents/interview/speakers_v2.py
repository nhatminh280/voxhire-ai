"""v2 ``quan_sat`` (plan 2b, task 5; spec 6.1, 6.2, 5.2): one transcript per speaker, interviewer presence, and the
throttled ``worker_degraded``. The AI never speaks here.

Twin of v1 (F13: the duplication is accepted, v1 stays frozen): ``SpeakerTranscriber`` is the HR voice sidecar of
``_wire_transcript`` (``agent.py``): one STT stream per microphone publication, de-duplicated by ``track.sid``, existing
tracks scanned at start, ``end_input`` when the audio is gone. Differences: it serves every speaker (not only HR),
and a failure is reported through ``on_failure``.

Identities (spec 6.2): ``candidate-<sid>`` is the candidate; ``iv-<sid>-*`` and ``hr-<sid>-*`` are interviewers (an HR
tab that publishes a mic is transcribed as an interviewer, its name is the LiveKit name); ``agent-<sid>`` and strangers
are never transcribed. Logs carry identities' roles, counts and exception class names only; never speech or names.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import suppress
from typing import Any, Literal, NamedTuple

from livekit import rtc
from livekit.agents.stt import SpeechEventType

from app.agents.interview.room_v2 import candidate_identity, is_interviewer
from app.contracts import INTERVIEWER_ID_PATTERN

logger = logging.getLogger("interview-agent")

NAME_MAX = 200  # ``InterviewerJoined`` / ``InterviewerLeft`` / ``InterviewerSpoke`` ``name`` (F14)
STT_FAILED = "stt_stream_failed"
DEGRADED_MIN_GAP_S = 60.0
_INTERVIEWER_ID = re.compile(INTERVIEWER_ID_PATTERN)
_ERROR_CODE = re.compile(r"^[a-z0-9_.-]{1,64}$")  # ``WorkerDegraded.error_code``; exception text never goes in it
_DEGRADED_COMPONENTS = ("stt", "tts")  # ``llm`` never comes from the worker: the LLM runs in the Orchestrator

SendEvent = Callable[[dict], Awaitable[bool]]


def _name_of(participant: Any) -> str:
    """The LiveKit display name cut to what the contract allows ('' when there is none)."""
    return str(getattr(participant, "name", "") or "")[:NAME_MAX]


class Speaker(NamedTuple):
    """Who a final transcript belongs to. ``name`` is already cut to 200 (F14)."""

    role: Literal["candidate", "interviewer"]
    identity: str
    name: str


def _audio_frames(track: Any) -> AsyncIterator[Any]:
    """The track's audio as the STT proves it in production: 24 kHz mono, 50 ms frames (as v1's HR sidecar)."""
    return rtc.AudioStream.from_track(track=track, sample_rate=24000, num_channels=1, frame_size_ms=50)


class SpeakerTranscriber:
    """One STT stream per microphone track of the candidate and of every interviewer; finals go to ``on_final``.

    ``stt_factory()`` returns a fresh STT stream (``push_frame`` / ``end_input`` / async iterator of speech events; in
    the worker ``StreamAdapter(stt, vad=...).stream()``), called once per track. ``on_final(speaker, text)`` gets only
    non-empty ``FINAL_TRANSCRIPT`` text, one at a time per stream, and never after ``closed`` is set. A stream that
    fails calls ``on_failure("stt_stream_failed")`` once and is dropped until that person publishes again (a new
    ``track.sid``, or the same track re-subscribed); other streams are not touched.
    """

    def __init__(self, room: Any, sid: str, stt_factory: Callable[[], Any],
                 on_final: Callable[[Speaker, str], Awaitable[None]], closed: asyncio.Event,
                 on_failure: Callable[[str], None]) -> None:
        self._room = room
        self._sid = sid
        self._stt_factory = stt_factory
        self._on_final = on_final
        self._closed = closed
        self._on_failure = on_failure
        self._wired: set[str] = set()
        self._tasks: set[asyncio.Task] = set()

    def start(self) -> None:
        """Listen for microphone tracks and wire those already in the room."""
        self._room.on("track_subscribed")(self._on_track)
        self._room.on("track_unsubscribed")(self._on_track_gone)
        for participant in list(self._room.remote_participants.values()):
            for publication in list(participant.track_publications.values()):
                if publication.subscribed and publication.track is not None:
                    self._on_track(publication.track, publication, participant)
        self._spawn(self._stop_on_close())

    def _speaker_of(self, participant: Any) -> Speaker | None:
        identity = getattr(participant, "identity", "")
        if identity == candidate_identity(self._sid):
            return Speaker("candidate", identity, _name_of(participant))
        if is_interviewer(identity, self._sid):
            return Speaker("interviewer", identity, _name_of(participant))
        return None  # agent-<sid> and strangers

    def _on_track(self, track: Any, publication: Any, participant: Any) -> None:
        if self._closed.is_set():
            return
        if getattr(publication, "source", None) != rtc.TrackSource.SOURCE_MICROPHONE:
            return
        speaker = self._speaker_of(participant)
        if speaker is None or track.sid in self._wired:
            return
        try:
            stream = self._stt_factory()
        except Exception as exc:  # noqa: BLE001 - one speaker's STT must not stop the others
            logger.warning("speaker stt stream could not start: %s", type(exc).__name__)
            self._fail()
            return
        self._wired.add(track.sid)
        pump = self._spawn(self._pump(stream, track))
        self._spawn(self._consume(stream, speaker, pump))

    def _on_track_gone(self, track: Any, publication: Any, participant: Any) -> None:
        # A dropped subscription re-fires track_subscribed with the SAME sid once it comes back: forget the sid so
        # the re-subscribe wires a fresh stream (the permanent-dedupe trap v1's sidecar also avoids).
        if getattr(publication, "source", None) == rtc.TrackSource.SOURCE_MICROPHONE:
            self._wired.discard(track.sid)

    async def _pump(self, stream: Any, track: Any) -> None:
        try:
            async for event in _audio_frames(track):
                stream.push_frame(event.frame)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - a disposed track / closed stream ends this speaker's audio only
            logger.warning("speaker audio pump stopped: %s", type(exc).__name__)
        finally:
            # Track gone: commit the buffered tail so the last utterance is not lost.
            with suppress(Exception):
                stream.end_input()

    async def _consume(self, stream: Any, speaker: Speaker, pump: asyncio.Task) -> None:
        try:
            async for event in stream:
                if getattr(event, "type", None) != SpeechEventType.FINAL_TRANSCRIPT:
                    continue
                alternatives = getattr(event, "alternatives", None) or []
                text = str(getattr(alternatives[0], "text", "") or "").strip() if alternatives else ""
                if not text or self._closed.is_set():
                    continue
                try:
                    await self._on_final(speaker, text)
                except Exception as exc:  # noqa: BLE001 - the consumer of finals is not this stream's failure
                    logger.warning("speaker final not delivered (%s): %s", speaker.role, type(exc).__name__)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - never kill the job; drop this stream
            logger.warning("speaker stt stream failed (%s): %s; dropped until that person publishes again",
                           speaker.role, type(exc).__name__)
            pump.cancel()
            with suppress(Exception):
                await stream.aclose()
            self._fail()

    def _fail(self) -> None:
        try:
            self._on_failure(STT_FAILED)
        except Exception as exc:  # noqa: BLE001 - a reporting hint, never a failure of its own
            logger.warning("stt failure not reported: %s", type(exc).__name__)

    async def _stop_on_close(self) -> None:
        await self._closed.wait()
        for task in list(self._tasks):
            if task is not asyncio.current_task():
                task.cancel()

    def _spawn(self, coro: Any) -> asyncio.Task:
        task = asyncio.create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task


def wire_interviewer_presence(room: Any, sid: str, send_event: SendEvent) -> None:
    """Tell the Orchestrator when an interviewer (``iv-*``) or an HR tab (``hr-*``) joins or leaves the room.

    Every mode (the Orchestrator decides whether HR hears of it or it is only logged). People already in the room get
    one ``interviewer_joined``. Events go out in the order they happened (one chain); a failed send is logged and the
    chain goes on. An identity the server would reject (``INTERVIEWER_ID_PATTERN``) is skipped."""
    present: set[str] = set()
    tail: asyncio.Task | None = None
    live: set[asyncio.Task] = set()

    def _enqueue(event: dict) -> None:
        nonlocal tail
        prev = tail

        async def _send() -> None:
            if prev is not None:
                await asyncio.wait([prev])
            try:
                await send_event(event)
            except Exception as exc:  # noqa: BLE001 - presence is a hint, never fails the session
                logger.warning("%s not sent: %s", event["type"], type(exc).__name__)

        tail = asyncio.create_task(_send())
        live.add(tail)
        tail.add_done_callback(live.discard)

    def _event_for(participant: Any, kind: str) -> dict | None:
        identity = getattr(participant, "identity", "")
        if not is_interviewer(identity, sid):
            return None
        if not _INTERVIEWER_ID.match(identity):
            logger.debug("interviewer presence skipped: identity not valid for the contract")
            return None
        return {"type": kind, "participant_id": identity, "name": _name_of(participant)}

    def _joined(participant: Any) -> None:
        event = _event_for(participant, "interviewer_joined")
        if event is None or event["participant_id"] in present:
            return
        present.add(event["participant_id"])
        _enqueue(event)

    def _left(participant: Any) -> None:
        event = _event_for(participant, "interviewer_left")
        if event is None or event["participant_id"] not in present:
            return
        present.discard(event["participant_id"])
        _enqueue(event)

    room.on("participant_connected")(_joined)
    room.on("participant_disconnected")(_left)
    for participant in list(room.remote_participants.values()):
        _joined(participant)


class DegradedReporter:
    """Sends ``worker_degraded`` for an STT / TTS failure: at most one per component per ``min_gap_s``.

    ``report`` never blocks and never raises: the event goes out in a background task. The error code is a short
    identifier; anything that does not match the contract pattern becomes ``unknown`` (never exception text). The
    worker never reports ``llm`` (the LLM runs in the Orchestrator): such a call is ignored."""

    def __init__(self, send_event: SendEvent, clock: Callable[[], float] = time.monotonic,
                 min_gap_s: float = DEGRADED_MIN_GAP_S) -> None:
        self._send = send_event
        self._clock = clock
        self._min_gap_s = min_gap_s
        self._last: dict[str, float] = {}
        self._bg: set[asyncio.Task] = set()

    def report(self, component: Literal["stt", "tts"], error_code: str) -> None:
        if component not in _DEGRADED_COMPONENTS:
            logger.warning("worker_degraded ignored: the worker does not report this component")
            return
        now = self._clock()
        last = self._last.get(component)
        if last is not None and now - last < self._min_gap_s:
            return
        self._last[component] = now
        code = error_code if isinstance(error_code, str) and _ERROR_CODE.match(error_code) else "unknown"
        event = {"type": "worker_degraded", "component": component, "error_code": code}
        task = asyncio.create_task(self._deliver(event))
        self._bg.add(task)
        task.add_done_callback(self._bg.discard)

    async def _deliver(self, event: dict) -> None:
        try:
            await self._send(event)
        except Exception as exc:  # noqa: BLE001 - a hint to HR, never a failure of the session
            logger.warning("worker_degraded not sent: %s", type(exc).__name__)
