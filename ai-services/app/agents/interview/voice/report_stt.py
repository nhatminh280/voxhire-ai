"""Report STT (STT phần 2, cách 1): each committed candidate turn's audio is re-transcribed by AssemblyAI in the
background and its text goes to the Orchestrator as ``transcript_revised {ref, text}``, for what HR sees after the
session (evidence, report). The live conversation keeps the live STT's words.

The audio of a turn is the audio of its own segments (the ones whose FINALs make its words, kept by the segment STT's
probe), joined with 0.3 s of silence (``turn_audio.JOIN_GAP_S``) and encoded to ogg/opus in a thread, inside the turn's
task (spec "Bổ sung 21/11": a turn committed while its next segment's words were on their way is no longer skipped).

Nothing here is on the reply path: ``submit`` only starts a task; the send of a revision waits until the candidate is
quiet, so it never holds the driver's send lock when a turn commits. At most ``max_in_flight`` requests run at once, the
rest wait their turn. A failure (an error code, 429, a timeout) only costs that turn its revision: it keeps the live
text. At leave the work still running gets ``REPORT_DRAIN_S`` before ``worker_closed``, then it is cancelled.

AssemblyAI's copy is deleted once read. A request cancelled or timed out after its transcript was created hands the id
to the client's cleanup (poll until final, then DELETE, no revision), which runs on through the rest of the leave, never
in the way of ``worker_closed``; the close waits for it until ``REPORT_CLEANUP_UNTIL_S`` after the drain began. The ids
still not deleted then are appended to the pending-delete file (``STT_REPORT_PENDING_PATH``); each new transcriber
sweeps that file in the background (claims the ids, deletes them, adds back the ones AssemblyAI still holds).

On only for an AI-mode Vietnamese session with ``STT_REPORT_BATCH`` and ``ASSEMBLYAI_API_KEY`` set, and the whole-turn
STT on (``stt_whole_turn``: the gate as it was when that buffer was the audio; kept). Logs carry codes, counts, sizes and
times only, never the candidate's words.
"""
import asyncio
import logging
import time
from collections.abc import Awaitable, Callable

from livekit import rtc

from app.agents.interview.orchestrator_path import _EVENT_ID_UNSAFE
from app.agents.interview.voice.turn_audio import join_turn_audio
from app.config import settings
from app.infra.stt.assemblyai import AssemblyAIClient, ReportSttError
from app.infra.stt.pending_deletes import LOCK_WAIT_S, PendingDeletes
from app.orchestrator.utterance import is_hallucination

logger = logging.getLogger("interview-agent")

# Claude chọn: AssemblyAI gửi file 4,4–8,8 s mỗi câu ngắn (opus, 23 câu: p50 5,6 s, max 7,8 s); each request starts
# at its commit, so by the leave most are done. Bounded inside LiveKit's shutdown budget (see voice/session.py).
REPORT_DRAIN_S = 4.0
REPORT_CLOSE_WAIT_S = 1.0  # aclose: cancelled requests get this long to unwind; the cleanups too, with no drain before
# Claude chọn: the cleanups may run until this long after the drain began. Our own leave calls ctx.shutdown() just
# before the drain, and LiveKit gives the entrypoint 15 s from there: 11 s + a sweep's file operation (1,5 s) + the file
# write (lock wait 1 s) + the client close = at most ~13,5 s. A request cancelled at the drain has then had >= 11 s
# since its commit (AssemblyAI p50 5,6 s, max 7,8 s). When LiveKit started the shutdown the entrypoint may be cancelled
# before: the close then saves what is left at once (see ``aclose``). worker_closed never waits for any of it.
REPORT_CLEANUP_UNTIL_S = 11.0
FILE_OP_WAIT_S = LOCK_WAIT_S + 0.5  # the close waits this long for a sweep's file operation still in its thread
MAX_IN_FLIGHT = 2  # requests to AssemblyAI at once per worker (the trial account limits concurrency)
REVISION_MAX_CHARS = 4000  # ``TranscriptRevised.text`` max_length on the server
QUIET_POLL_S = 0.25  # a revision waiting for the candidate to be quiet looks again this often
MAX_REPORT_AUDIO_S = 90.0  # a turn with more audio is not sent (as the whole-turn STT's MAX_TURN_AUDIO_S)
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
                 clock: Callable[[], float] = time.monotonic, pending: PendingDeletes | None = None) -> None:
        self._client = client
        self._send = send
        self._clock = clock
        self._slots = asyncio.Semaphore(max_in_flight)
        self._keyterms: list[str] = []
        self._tasks: set[asyncio.Task] = set()  # one per submitted turn: its request, then its revision's send
        self._cancelled: set[asyncio.Task] = set()  # cancelled by the drain, still unwinding (handing their id over)
        self._closed = False
        self._drained_at: float | None = None  # ``clock`` time the drain began
        self._pending = pending  # the pending-delete file (None: ids left at close are only counted)
        self._sweep: asyncio.Task | None = None
        self._claimed: set[str] = set()  # taken out of the file by the sweep, not deleted (nor added back) yet
        self._file_ops: set[asyncio.Task] = set()  # the sweep's claim / add-back, running in a thread
        self._shut = False

    def set_keyterms(self, terms: list[str]) -> None:
        """The session vocabulary (the driver's terms), sent as keyterms with every request from now on."""
        self._keyterms = list(terms)

    def submit(self, ref: str, frames: list[rtc.AudioFrame]) -> None:
        """Re-transcribe one committed turn (its segments' audio) in the background. Never waits, never raises."""
        try:
            if self._closed:
                logger.info("report stt: skipped (closed)")
                return
            self._spawn(self._turn(ref, frames))
        except Exception as exc:  # noqa: BLE001 - a bug here must never cost the candidate's turn
            logger.warning("report stt: skipped (%s)", type(exc).__name__)

    def start_sweep(self) -> None:
        """Delete, in the background, the ids an earlier worker left in the pending-delete file. Never waits, never
        raises; nothing without a file."""
        if self._pending is None or self._sweep is not None:
            return
        try:
            self._sweep = asyncio.get_running_loop().create_task(self._sweep_pending())
        except Exception as exc:  # noqa: BLE001 - the session goes on, the ids stay in the file
            logger.warning("report stt: sweep failed (%s)", type(exc).__name__)

    async def drain(self, timeout_s: float) -> None:
        """The session is over: wait up to ``timeout_s`` for the turns still running, cancel the rest (they keep the
        live text; their AssemblyAI ids go to the client's cleanup, not waited for here). Nothing new starts after it.
        One line: how many of those finished in time."""
        self._closed = True
        self._drained_at = self._clock()
        pending = set(self._tasks)
        late: set[asyncio.Task] = set()
        if pending:
            _, late = await asyncio.wait(pending, timeout=timeout_s)
            for task in late:
                self._cancel(task)
        logger.info("report stt: drain %d/%d", len(pending) - len(late), len(pending))

    async def aclose(self) -> None:
        """Cancel what is left, let the cleanups run until ``REPORT_CLEANUP_UNTIL_S`` after the drain began
        (``REPORT_CLOSE_WAIT_S`` without a drain, none when this task is being cancelled: the job is shutting down and
        ``worker_closed`` may wait for it), save the ids AssemblyAI still holds to the pending-delete file, close the
        client. Never raises, but a cancellation goes on once the ids are saved."""
        self._closed = True
        try:
            await self._wind_down()
        except asyncio.CancelledError:
            await self._shut_down()
            raise
        await self._shut_down()

    async def _wind_down(self) -> None:
        try:
            for task in list(self._tasks):
                if task not in self._cancelled:
                    self._cancel(task)
            if self._tasks:  # quick: a cancelled request hands its id over without awaiting
                await asyncio.wait(set(self._tasks), timeout=REPORT_CLOSE_WAIT_S)
            await self._client.wait_cleanups(self._cleanup_budget())
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - closing must not mask what ended the session
            logger.warning("report stt close failed: %s", type(exc).__name__)

    def _cleanup_budget(self) -> float:
        task = asyncio.current_task()
        if task is not None and task.cancelling():
            return 0.0
        if self._drained_at is None:
            return REPORT_CLOSE_WAIT_S
        return max(0.0, self._drained_at + REPORT_CLEANUP_UNTIL_S - self._clock())

    async def _shut_down(self) -> None:
        """Once: stop the cleanups and the sweep, save what is left, close the client. Never raises."""
        if self._shut:
            return
        self._shut = True
        try:
            if self._sweep is not None:
                self._sweep.cancel()
            if self._file_ops:  # a claim in its thread: its ids must reach ``_claimed`` first
                await asyncio.wait(set(self._file_ops), timeout=FILE_OP_WAIT_S)
            left = set(self._client.stop()) | self._claimed
            await self._save(sorted(left))
            await self._client.aclose()
        except Exception as exc:  # noqa: BLE001 - closing must not mask what ended the session
            logger.warning("report stt close failed: %s", type(exc).__name__)

    async def _save(self, ids: list[str]) -> None:
        """Append ``ids`` to the pending-delete file. One count line, never the ids."""
        if not ids:
            return
        if self._pending is None:
            logger.warning("report stt: pending delete not saved %d (no_file)", len(ids))
            return
        try:
            saved = await asyncio.to_thread(self._pending.add, ids)
        except Exception as exc:  # noqa: BLE001 - those transcripts stay on AssemblyAI: counted
            logger.warning("report stt: pending delete not saved %d (%s)", len(ids), type(exc).__name__)
            return
        self._claimed.difference_update(ids)
        logger.info("report stt: pending delete saved %d", saved)

    def _spawn(self, coro) -> None:  # noqa: ANN001 (coroutine)
        task = asyncio.get_running_loop().create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def _cancel(self, task: asyncio.Task) -> None:
        task.cancel()
        self._cancelled.add(task)
        task.add_done_callback(self._cancelled.discard)

    async def _turn(self, ref: str, frames: list[rtc.AudioFrame]) -> None:
        """One turn, in a slot (in submit order, at most ``max_in_flight`` at once): its audio encoded in a thread, its
        request; then its revision, sent after the slot is free."""
        async with self._slots:
            try:
                ogg = await asyncio.to_thread(join_turn_audio, frames)
            except Exception as exc:  # noqa: BLE001 - a bad frame must cost only this turn's revision
                logger.info("report stt: failed (%s)", type(exc).__name__)
                return
            finally:
                frames = None  # the raw PCM is not held through the request: only the ogg from here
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

    async def _sweep_pending(self) -> None:
        """Claim the file's ids, delete each (one at a time, off the reply path), add back the ones still there. One
        count line: deleted / claimed. Cancelled (the close), the ids claimed and not deleted are saved by the close."""
        try:
            ids = await asyncio.shield(self._file_op(self._pending.claim, on_done=self._claimed.update))
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - the ids stay in the file for the next sweep
            logger.warning("report stt: sweep failed (%s)", type(exc).__name__)
            return
        if not ids:
            return
        try:
            deleted = 0
            for tid in ids:
                if await self._client.delete(tid):
                    deleted += 1
                    self._claimed.discard(tid)
            left = [tid for tid in ids if tid in self._claimed]
            if left:
                await asyncio.shield(self._file_op(self._pending.add, left,
                                                   on_done=lambda _n: self._claimed.difference_update(left)))
            logger.info("report stt: sweep %d/%d", deleted, len(ids))
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - what is still claimed is saved at close
            logger.warning("report stt: sweep failed (%s)", type(exc).__name__)

    def _file_op(self, fn: Callable, *args, on_done: Callable) -> asyncio.Task:  # noqa: ANN002
        """``fn(*args)`` on the pending-delete file, in a thread, as a task the sweep's cancellation does not stop (the
        thread would go on anyway): ``on_done`` gets its result as soon as it succeeds, and the close waits for it, so
        a claim is never lost between the file and ``_claimed``."""
        task = asyncio.ensure_future(asyncio.to_thread(fn, *args))

        def _done(t: asyncio.Task) -> None:
            if not t.cancelled() and t.exception() is None:
                on_done(t.result())

        task.add_done_callback(_done)  # before any waiter's callback: it runs first
        self._file_ops.add(task)
        task.add_done_callback(self._file_ops.discard)
        return task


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
    path = settings.stt_report_pending_path.strip()
    report = ReportTranscriber(AssemblyAIClient(settings.assemblyai_api_key.strip()), send,
                               pending=PendingDeletes(path) if path else None)
    report.start_sweep()  # an earlier worker's leftovers, in the background
    return report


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
