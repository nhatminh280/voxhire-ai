import base64
import json
from uuid import uuid4

import pytest

from app.config import settings
from app.services import livekit_service


def _jwt_claims(token: str) -> dict:
    """Decode a JWT's payload without verifying (tests assert grants, not
    signatures — the signature is the API secret's job)."""
    payload = token.split(".")[1]
    payload += "=" * (-len(payload) % 4)  # re-pad base64url
    return json.loads(base64.urlsafe_b64decode(payload))


def test_room_name_is_deterministic():
    iid = uuid4()
    assert livekit_service.room_name_for(iid) == f"interview-{iid}"


def test_meeting_url_points_at_frontend():
    iid = uuid4()
    url = livekit_service.meeting_url_for(iid)
    assert url == f"{settings.frontend_url.rstrip('/')}/interview/{iid}"


def test_access_token_is_a_jwt():
    token = livekit_service.create_access_token(
        room="interview-1", identity="candidate-1", name="Candidate"
    )
    assert isinstance(token, str)
    # A JWT has three dot-separated segments.
    assert token.count(".") == 2
    assert len(token) > 20


def test_tokens_differ_per_identity():
    t1 = livekit_service.create_access_token("room", "id-1")
    t2 = livekit_service.create_access_token("room", "id-2")
    assert t1 != t2


def test_observer_token_is_subscribe_only_by_default():
    """P12: the observer token (voice off, the default) can publish nothing —
    no tracks, no data — only subscribe."""
    token = livekit_service.create_observer_token("room-1", "hr-iv-1")
    grants = _jwt_claims(token)["video"]
    assert grants["roomJoin"] is True
    assert grants["room"] == "room-1"
    assert grants["canSubscribe"] is True
    assert grants["canPublish"] is False
    assert grants["canPublishData"] is False
    assert "canPublishSources" not in grants


def test_observer_token_voice_grants_mic_publish_only():
    """P14 tier 2 (HR_VOICE_ENABLED): voice=True grants the observer mic
    publish ONLY — canPublishSources supersedes canPublish, so still no
    camera, no screen share, no data messages."""
    token = livekit_service.create_observer_token(
        "room-1", "hr-iv-1", voice=True
    )
    grants = _jwt_claims(token)["video"]
    assert grants["canSubscribe"] is True
    assert grants["canPublish"] is True
    assert grants["canPublishSources"] == ["MICROPHONE"]
    assert grants["canPublishData"] is False


@pytest.mark.asyncio
async def test_dispatch_interview_agent_creates_livekit_dispatch(monkeypatch):
    created = {}

    class FakeAgentDispatch:
        async def list_dispatch(self, room_name):
            raise AssertionError("dispatch should not preflight list_dispatch")

        async def create_dispatch(self, request):
            created["request"] = request
            return request

    class FakeLiveKitAPI:
        def __init__(self, **kwargs):
            created["api_kwargs"] = kwargs
            self.agent_dispatch = FakeAgentDispatch()

        async def aclose(self):
            created["closed"] = True

    monkeypatch.setattr(livekit_service.api, "LiveKitAPI", FakeLiveKitAPI)

    interview_id = uuid4()
    result = await livekit_service.dispatch_interview_agent(
        "room-1", interview_id, "en"
    )

    request = created["request"]
    metadata = json.loads(request.metadata)
    assert request.room == "room-1"
    assert request.agent_name == settings.livekit_agent_name
    assert metadata == {
        "interview_id": str(interview_id),
        "config": {"language": "en"},
    }
    assert result == {"dispatched": True, "agent_name": settings.livekit_agent_name}
    assert created["closed"] is True
