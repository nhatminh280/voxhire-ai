"""Report STT (STT phần 2, cách 1): each committed candidate turn's audio is re-transcribed by AssemblyAI in the
background and its text goes to the Orchestrator as ``transcript_revised {ref, text}``, for what HR sees after the
session (evidence, report). The live conversation keeps the live STT's words.

Nothing here is on the reply path: ``submit`` only starts a task; the send of a revision waits until the candidate is
quiet, so it never holds the driver's send lock when a turn commits. At most ``max_in_flight`` requests run at once, the
rest wait their turn. A failure (an error code, 429, a timeout) only costs that turn its revision: it keeps the live
text. At leave the work still running gets ``REPORT_DRAIN_S`` before ``worker_closed``, then it is cancelled.

On only for an AI-mode Vietnamese session with ``STT_REPORT_BATCH`` and ``ASSEMBLYAI_API_KEY`` set, and the whole-turn
audio kept (``stt_whole_turn``). Logs carry codes, counts, sizes and times only, never the candidate's words.
"""
import asyncio
import logging
import time
from collections.abc import Awaitable, Callable

from app.agents.interview.orchestrator_path import _EVENT_ID_UNSAFE
from app.config import settings
from app.infra.stt.assemblyai import AssemblyAIClient, ReportSttError
from app.orchestrator.utterance import is_hallucination

logger = logging.getLogger("interview-agent")

# Claude chọn: AssemblyAI gửi file 4,4–8,8 s mỗi câu ngắn (opus, 23 câu: p50 5,6 s, max 7,8 s); each request starts
# at its commit, so by the leave most are done. Bounded inside LiveKit's shutdown budget (see voice/session.py).
REPORT_DRAIN_S = 4.0
REPORT_CLOSE_WAIT_S = 1.0  # aclose: cancelled requests get this long to delete their AssemblyAI transcript
MAX_IN_FLIGHT = 2  # requests to AssemblyAI at once per worker (the trial account limits concurrency)
REVISION_MAX_CHARS = 4000  # ``TranscriptRevised.text`` max_length on the server
QUIET_POLL_S = 0.25  # a revision waiting for the candidate to be quiet looks again this often
_REF_JOB_MAX = 64  # job id part of a ref: ``<job>-t<n>`` stays inside the 80 chars of ``PART_REF_PATTERN``

Send = Callable[[dict], Awaitable[object]]


class TurnRefs:
    """The refs of one job's committed turns, ``<job>-t<n>``: unique within the SESSION, since a redispatched job
    restarts its counter but has another job id (the Orchestrator keeps the first revision of a ref)."""

    def __init__(self, job_id: str) -> None:
        self._safe = _EVENT_ID_UNSAFE.sub("", job_id or "")[:_REF_JOB_MAX] or "job"
        self._n = 0

    def next(self) -> str:
        self._n += 1
        return f"{self._safe}-t{self._n}"


def quiet_send(send: Send, *, busy: Callable[[], bool], ended: Callable[[], bool]) -> Send:
    """``send`` once the candidate is quiet (``busy`` false: not speaking, nor within the quiet window after), so a
    revision never holds the driver's send lock when the next turn commits; at once when the session is over
    (``ended``: no turn can come any more). A hook that raises counts as quiet."""

    def _wait() -> bool:
        try:
            return not ended() and bool(busy())
        except Exception:  # noqa: BLE001 - a hook must never keep a revision back for ever
            return False

    async def _send(event: dict) -> object:
        while _wait():
            await asyncio.sleep(QUIET_POLL_S)
        return await send(event)

    return _send


class ReportTranscriber:
    """One job's report transcriptions: ``submit`` per committed turn, ``drain`` at leave, ``aclose`` at the end."""

    def __init__(self, client: AssemblyAIClient, send: Send, *, max_in_flight: int = MAX_IN_FLIGHT,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self._client = client
        self._send = send
        self._clock = clock
        self._slots = asyncio.Semaphore(max_in_flight)
        self._keyterms: list[str] = []
        self._tasks: set[asyncio.Task] = set()  # one per submitted turn: its request, then its revision's send
        self._cancelled: set[asyncio.Task] = set()  # cancelled by the drain, still unwinding (deleting)
        self._closed = False

    def set_keyterms(self, terms: list[str]) -> None:
        """The session vocabulary (the driver's terms), sent as keyterms with every request from now on."""
        self._keyterms = list(terms)

    def submit(self, ref: str, ogg: bytes) -> None:
        """Re-transcribe one committed turn (its ogg) in the background. Never waits, never raises."""
        try:
            if self._closed:
                logger.info("report stt: skipped (closed)")
                return
            self._spawn(self._turn(ref, ogg))
        except Exception as exc:  # noqa: BLE001 - a bug here must never cost the candidate's turn
            logger.warning("report stt: skipped (%s)", type(exc).__name__)

    async def drain(self, timeout_s: float) -> None:
        """The session is over: wait up to ``timeout_s`` for the turns still running, cancel the rest (they keep the
        live text). Nothing new starts after it. One line: how many of those finished in time."""
        self._closed = True
        pending = set(self._tasks)
        late: set[asyncio.Task] = set()
        if pending:
            _, late = await asyncio.wait(pending, timeout=timeout_s)
            for task in late:
                self._cancel(task)
        logger.info("report stt: drain %d/%d", len(pending) - len(late), len(pending))

    async def aclose(self) -> None:
        """Cancel what is left, give the cancelled requests ``REPORT_CLOSE_WAIT_S`` to delete their transcript, close
        the client. Never raises."""
        self._closed = True
        try:
            for task in list(self._tasks):
                if task not in self._cancelled:
                    self._cancel(task)
            if self._tasks:
                await asyncio.wait(set(self._tasks), timeout=REPORT_CLOSE_WAIT_S)
            await self._client.aclose()
        except Exception as exc:  # noqa: BLE001 - closing must not mask what ended the session
            logger.warning("report stt close failed: %s", type(exc).__name__)

    def _spawn(self, coro) -> None:  # noqa: ANN001 (coroutine)
        task = asyncio.get_running_loop().create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def _cancel(self, task: asyncio.Task) -> None:
        task.cancel()
        self._cancelled.add(task)
        task.add_done_callback(self._cancelled.discard)

    async def _turn(self, ref: str, ogg: bytes) -> None:
        """One turn: its request (in a slot), then its revision, sent after the slot is free."""
        async with self._slots:
            started = self._clock()
            try:
                text = await self._client.transcribe(ogg, list(self._keyterms), language="vi")
            except ReportSttError as exc:
                logger.info("report stt: failed (%s)", exc.code)
                return
            except Exception as exc:  # noqa: BLE001 - a bug must cost only this turn's revision
                logger.info("report stt: failed (%s)", type(exc).__name__)
                return
            logger.info("report stt: ok %d ms, %d KB", round((self._clock() - started) * 1000), round(len(ogg) / 1024))
        text = (text or "").strip()
        reason = ("empty" if not text else "hallucination" if is_hallucination(text)
                  else "too_long" if len(text) > REVISION_MAX_CHARS else None)
        if reason is not None:
            logger.info("report stt: skipped (%s)", reason)
            return
        await self._revise(ref, text)

    async def _revise(self, ref: str, text: str) -> None:
        try:
            reply = await self._send({"type": "transcript_revised", "ref": ref, "text": text})
        except Exception as exc:  # noqa: BLE001 - the turn keeps the live text
            logger.warning("report stt: revision not sent (%s)", type(exc).__name__)
            return
        if not reply:
            logger.info("report stt: revision not sent")  # the driver logged why (class and status)
        elif isinstance(reply, dict) and reply.get("rejected"):
            logger.info("report stt: revision rejected")  # too late (grading began) or a ref already revised


def build_report_stt(language: str | None, mode: str | None, send: Send) -> ReportTranscriber | None:
    """The session's report transcriber, or None. With ``STT_REPORT_BATCH`` off (the default) nothing is built or
    logged; with it on, one line says whether it runs (``on``) or why not (``off (<reason>)``)."""
    if not settings.stt_report_batch:
        return None
    lang = (language or "").strip().lower()  # as the fixer: "vi-VN" is not the measured Vietnamese
    reason = ("not_ai" if mode != "ai" else "not_vi" if lang != "vi"
              else "no_key" if not settings.assemblyai_api_key.strip()
              else "no_turn_audio" if not settings.stt_whole_turn else None)
    if reason is not None:
        logger.info("report stt: off (%s)", reason)
        return None
    logger.info("report stt: on")
    return ReportTranscriber(AssemblyAIClient(settings.assemblyai_api_key.strip()), send)


async def drain_report_stt(report: ReportTranscriber | None) -> None:
    """At leave, before ``worker_closed``: bounded by ``REPORT_DRAIN_S``. Never raises."""
    if report is None:
        return
    try:
        await report.drain(REPORT_DRAIN_S)
    except Exception as exc:  # noqa: BLE001 - the leave goes on
        logger.warning("report stt drain failed: %s", type(exc).__name__)


async def close_report_stt(report: ReportTranscriber | None) -> None:
    if report is not None:
        await report.aclose()
