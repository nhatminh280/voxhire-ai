import json
from datetime import timedelta
from uuid import UUID

from livekit import api

from app.common.language import normalize_language
from app.config import settings


def _http_url(ws_url: str) -> str:
    return ws_url.replace("wss://", "https://").replace("ws://", "http://")


def room_name_for(interview_id: UUID) -> str:
    return f"interview-{interview_id}"


def meeting_url_for(interview_id: UUID, token: str | None = None) -> str:
    """Human-facing link the candidate opens (handled by the frontend).

    ``token`` is the candidate link token (auth_service); the candidate room
    reads it from ``?t=`` and sends it on every candidate-facing call.
    """
    url = f"{settings.frontend_url.rstrip('/')}/interview/{interview_id}"
    return f"{url}?t={token}" if token else url


async def send_room_data(
    room_name: str,
    payload: dict,
    destination_identities: list[str] | None = None,
) -> None:
    """Send a JSON data message into a LiveKit room: to every participant, or
    only to ``destination_identities`` (e.g. HR-only data the candidate's
    browser must never receive)."""
    lkapi = api.LiveKitAPI(
        url=_http_url(settings.livekit_url),
        api_key=settings.livekit_api_key,
        api_secret=settings.livekit_api_secret,
    )
    try:
        request = api.SendDataRequest(
            room=room_name,
            data=json.dumps(payload).encode(),
        )
        if destination_identities:
            request.destination_identities.extend(destination_identities)
        await lkapi.room.send_data(request)
    finally:
        await lkapi.aclose()


async def remove_participant(room_name: str, identity: str) -> None:
    """Kick one participant out of the room (e.g. a superseded candidate tab)."""
    lkapi = api.LiveKitAPI(
        url=_http_url(settings.livekit_url),
        api_key=settings.livekit_api_key,
        api_secret=settings.livekit_api_secret,
    )
    try:
        await lkapi.room.remove_participant(
            api.RoomParticipantIdentity(room=room_name, identity=identity)
        )
    finally:
        await lkapi.aclose()


def _is_agent(identity: str) -> bool:
    return identity.startswith("agent-") or identity == settings.livekit_agent_name


async def agent_identities(room_name: str) -> list[str]:
    """Identities of the interview agent(s) in the room (empty: no worker)."""
    lkapi = api.LiveKitAPI(
        url=_http_url(settings.livekit_url),
        api_key=settings.livekit_api_key,
        api_secret=settings.livekit_api_secret,
    )
    try:
        participants = await lkapi.room.list_participants(
            api.ListParticipantsRequest(room=room_name)
        )
        return [p.identity for p in participants.participants if _is_agent(p.identity)]
    finally:
        await lkapi.aclose()


async def agent_in_room(room_name: str) -> bool:
    """Return True if the interview agent is already participating in the room."""
    lkapi = api.LiveKitAPI(
        url=_http_url(settings.livekit_url),
        api_key=settings.livekit_api_key,
        api_secret=settings.livekit_api_secret,
    )
    try:
        participants = await lkapi.room.list_participants(
            api.ListParticipantsRequest(room=room_name)
        )
        return any(
            p.identity.startswith("agent-") or p.identity == settings.livekit_agent_name
            for p in (participants.participants or [])
        )
    except Exception:
        return False
    finally:
        await lkapi.aclose()


async def dispatch_interview_agent(
    room_name: str,
    interview_id: UUID,
    language: str,
    integrity_notice: str = "counter",
) -> dict:
    """Ensure the configured LiveKit interview agent is dispatched to a room."""
    lkapi = api.LiveKitAPI(
        url=_http_url(settings.livekit_url),
        api_key=settings.livekit_api_key,
        api_secret=settings.livekit_api_secret,
    )
    try:
        metadata = {
            "interview_id": str(interview_id),
            # The worker routes on this (vi -> Orchestrator): always en / vi.
            "config": {
                "language": normalize_language(language),
                "integrity_notice": integrity_notice,  # C3, task 3.16
            },
        }
        dispatch = await lkapi.agent_dispatch.create_dispatch(
            api.CreateAgentDispatchRequest(
                room=room_name,
                agent_name=settings.livekit_agent_name,
                metadata=json.dumps(metadata),
            )
        )
        return {
            "dispatched": True,
            "agent_name": getattr(dispatch, "agent_name", settings.livekit_agent_name),
        }
    finally:
        await lkapi.aclose()


def create_access_token(
    room: str,
    identity: str,
    name: str | None = None,
    ttl: int | None = None,
) -> str:
    """Mint a LiveKit JWT granting join rights to ``room``."""
    grants = api.VideoGrants(
        room_join=True,
        room=room,
        can_publish=True,
        can_subscribe=True,
        can_publish_data=True,
    )
    token = (
        api.AccessToken(settings.livekit_api_key, settings.livekit_api_secret)
        .with_identity(identity)
        .with_name(name or identity)
        .with_grants(grants)
        .with_ttl(timedelta(seconds=ttl or settings.livekit_token_ttl))
    )
    return token.to_jwt()


# What a participant of a human-led call publishes (SOW-13 P4): camera and
# microphone, never a screen share.
# LiveKit reads canPublishSources as the LOWER-case source names: an
# upper-case name matches nothing and every publish times out ("no
# permission to publish track").
CALL_SOURCES = ("camera", "microphone")


def create_call_token(
    room: str,
    identity: str,
    name: str | None = None,
    ttl: int | None = None,
) -> str:
    """Mint a LiveKit JWT for one side of a human-led call (SOW-13 P4, §5.4).

    The holder publishes their camera and microphone (``CALL_SOURCES``) and
    data messages — the shared notepad (topic ``notepad``) and the
    interviewer's ``ui:mode`` / ``ui:problem`` — and subscribes to everyone
    else. No AI worker is in such a room.
    """
    grants = api.VideoGrants(
        room_join=True,
        room=room,
        can_subscribe=True,
        can_publish=True,
        can_publish_sources=list(CALL_SOURCES),
        can_publish_data=True,
    )
    token = (
        api.AccessToken(settings.livekit_api_key, settings.livekit_api_secret)
        .with_identity(identity)
        .with_name(name or identity)
        .with_grants(grants)
        .with_ttl(timedelta(seconds=ttl or settings.livekit_token_ttl))
    )
    return token.to_jwt()


def create_observer_token(
    room: str,
    identity: str,
    name: str | None = None,
    ttl: int | None = None,
    mode: str = "ai_led",
) -> str:
    """Mint a subscribe-only LiveKit JWT (HR observer, P12 tier 1).

    The observer hears and sees the session but can publish nothing — no
    tracks, no data messages. All HR control goes through the authenticated
    backend routes, never the room's data channel.

    ``mode`` (D19/D20, task 2.9): in a ``proctored`` (OA) or ``ai_led``
    session the HR user joins HIDDEN and publishes nothing — the candidate
    never sees or hears them (the P14 HR-voice mic grant is gone with D20;
    HR queues a question for the AI instead). In a ``human_led`` session HR is
    the interviewer: visible, camera + microphone, still no data messages
    (control goes through the backend).
    """
    if mode == "human_led":
        sources = list(CALL_SOURCES)
        grants = api.VideoGrants(
            room_join=True, room=room, can_subscribe=True, can_publish_data=False,
            can_publish=True, can_publish_sources=sources,
        )
    else:
        grants = api.VideoGrants(
            room_join=True, room=room, can_subscribe=True, can_publish_data=False,
            can_publish=False, hidden=True,
        )
    token = (
        api.AccessToken(settings.livekit_api_key, settings.livekit_api_secret)
        .with_identity(identity)
        .with_name(name or identity)
        .with_grants(grants)
        .with_ttl(timedelta(seconds=ttl or settings.livekit_token_ttl))
    )
    return token.to_jwt()
