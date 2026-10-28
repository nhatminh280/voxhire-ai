"""Voice worker side of the AI Orchestrator: send events, run the actions that come back.

The worker knows no FSM rule (what to say, when a part ends, how a rejoin goes): it forwards what
the candidate does as events and carries out ``say`` / ``switch_mode`` / ``end`` in the order the
server returns them.
"""

import asyncio
import logging
import time
from collections.abc import Callable

import httpx

from app.orchestrator.actions import END_STATES

logger = logging.getLogger(__name__)

APOLOGY = "Xin lỗi, mình gặp chút trục trặc. Bạn nói lại giúp mình nhé?"  # (Claude chọn)
START_RETRY_S = 1.0  # R12: pause between the two create_session attempts
_REMINDING_POLL_S = 0.05  # R19: how often a say re-checks the proctoring reminder flag


class OrchestratorUnavailable(Exception):
    """The Orchestrator could not be reached to create the session (the caller falls back)."""


class OrchestratorClient:
    """HTTP client of the Orchestrator service (``POST /sessions``, ``POST /sessions/{id}/events``)."""

    def __init__(self, base_url: str, timeout: float = 75.0, *,
                 transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._base = base_url.rstrip("/")
        # R15: one event can take up to 3 x 15 s (agent turn retries) plus the wait for the
        # session lock when another event is running.
        self._timeout = timeout
        self._transport = transport  # (Claude chọn) injected by tests

    async def _post(self, path: str, body: dict) -> dict:
        async with httpx.AsyncClient(timeout=self._timeout, transport=self._transport) as client:
            r = await client.post(f"{self._base}{path}", json=body)
            r.raise_for_status()
            return r.json()

    async def create_session(self, body: dict) -> dict:
        return await self._post("/sessions", body)

    async def send(self, interview_id: str, event: dict) -> dict:
        return await self._post(f"/sessions/{interview_id}/events", event)


class OrchestratorDriver:
    """Turns candidate activity into Orchestrator events and runs the returned actions."""

    def __init__(self, client, backend, interview_id: str, *, max_failures: int,
                 unreachable_s: float, reminding: asyncio.Event, user_busy: Callable[[], bool],
                 clock: Callable[[], float] = time.monotonic) -> None:
        self._client = client
        self._backend = backend
        self._id = interview_id
        self._max_failures = max_failures
        self._unreachable_s = unreachable_s
        self._reminding = reminding
        self._user_busy = user_busy
        self._clock = clock
        self.session = None  # the LiveKit AgentSession, assigned once the room is joined
        self.ended = False
        self._turn_failures = 0  # R6: consecutive candidate-turn failures
        self._tick_down_since: float | None = None  # R6: start of the current tick outage
        self._send_lock = asyncio.Lock()  # one event at a time to the server [Rv22]
        self._run_lock = asyncio.Lock()  # one action list at a time on the line

    # ----- events -----

    async def _send(self, event: dict) -> dict:
        async with self._send_lock:
            return await self._client.send(self._id, event)

    async def start(self, body: dict) -> dict:
        """Create the session; two attempts, then ``OrchestratorUnavailable`` (R12)."""
        last: Exception | None = None
        for attempt in range(2):
            try:
                return await self._client.create_session(body)
            except Exception as exc:  # noqa: BLE001 - any failure counts as "unreachable"
                last = exc
                logger.warning("orchestrator create_session attempt %d failed: %s", attempt + 1, exc)
                if attempt == 0:
                    await asyncio.sleep(START_RETRY_S)
        raise OrchestratorUnavailable(str(last)) from last

    async def _handle(self, resp: dict) -> None:
        """Run a response's actions; R21: an end state always ends the call, once."""
        if resp.get("rejected"):
            logger.info("orchestrator rejected: %s", resp["rejected"])
        await self.run(resp.get("actions") or [])
        if resp.get("state") in END_STATES and not self.ended:
            await self.run([{"end": True}])

    async def _send_and_handle(self, event: dict) -> bool:
        """Send, then run the response. False if the send failed (nothing ran)."""
        try:
            resp = await self._send(event)
        except Exception as exc:  # noqa: BLE001 - the caller decides what a failure means
            logger.warning("orchestrator %s failed: %s", event["type"], exc)
            return False
        await self._handle(resp)
        return True

    async def bootstrap(self, view: dict) -> None:
        """First move once the candidate is in the room, from the session's current state."""
        state = view.get("state")
        if state in END_STATES:
            await self.run([{"end": True}])
        elif state == "scheduled":
            await self._send_and_handle({"type": "candidate_joined"})
        elif state == "disconnected":
            await self._send_and_handle({"type": "candidate_rejoined"})
        elif state in ("in_qa", "in_coding"):
            # R20: the previous worker died mid-session; leave then rejoin so the server
            # repeats the open question (and the screen) as it does for any rejoin.
            await self._send_and_handle({"type": "candidate_left"})
            if not self.ended:
                await self._send_and_handle({"type": "candidate_rejoined"})
        # precheck / in_quiz: wait for the front end (or the server's glue).

    async def on_reconnected(self) -> None:
        """Network dropped but the page did not reload (R13)."""
        if not self.ended:
            await self._send_and_handle({"type": "candidate_rejoined"})

    async def on_candidate_turn(self, text: str) -> None:
        if self.ended or not text.strip():
            return
        if await self._send_and_handle({"type": "candidate_spoke", "text": text}):
            self._turn_failures = 0
            return
        self._turn_failures += 1  # R6: failures 1..max say sorry, the next one ends
        if self._turn_failures <= self._max_failures:
            await self.run([{"say": APOLOGY}])
        else:
            await self.run([{"end": True}])

    async def tick_once(self) -> None:
        if self.ended or self._user_busy():  # R7: never talk over the candidate
            return
        if await self._send_and_handle({"type": "tick"}):
            self._tick_down_since = None
            return
        now = self._clock()
        if self._tick_down_since is None:
            self._tick_down_since = now
        if now - self._tick_down_since >= self._unreachable_s:  # R6: silent until it lasts
            await self.run([{"end": True}])

    async def on_session_closed(self) -> None:
        """The candidate left the room: tell the server unless the call already ended."""
        if not self.ended:
            try:
                await self._send({"type": "candidate_left"})
            except Exception as exc:  # noqa: BLE001 - leaving anyway
                logger.warning("orchestrator candidate_left failed: %s", exc)
        self.ended = True

    def mark_ended(self) -> None:
        """VoxHire ended the session itself (R14): stop forwarding, call nothing."""
        self.ended = True

    # ----- actions -----

    async def run(self, actions: list[dict]) -> None:
        async with self._run_lock:
            for action in actions:
                if self.ended:
                    return
                if "say" in action:
                    if not await self._say(action["say"]):
                        return
                elif "switch_mode" in action:
                    await self._backend.switch_mode(self._id, action["switch_mode"])
                elif action.get("end"):
                    self.ended = True
                    await self._backend.end_interview(self._id)
                else:
                    logger.warning("unknown orchestrator action: %s", action)

    async def _say(self, text: str) -> bool:
        """Speak and wait until played out. False when the session is gone [Rv21]."""
        while self._reminding.is_set():  # R19: a proctoring reminder holds the line
            await asyncio.sleep(_REMINDING_POLL_S)
        try:
            if self.session is None:
                raise RuntimeError("no session")
            await self.session.say(text, allow_interruptions=True).wait_for_playout()  # R7
        except RuntimeError as exc:
            logger.warning("say skipped (session closed): %s", exc)
            return False
        return True
