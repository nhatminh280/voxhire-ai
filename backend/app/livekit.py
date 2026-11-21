"""LiveKit access tokens (HS256 JWT with a video grant) — no SDK needed."""
import time

import jwt
from fastapi import HTTPException

from . import config


def token(room: str, identity: str, name: str, *, publish: bool = True, hidden: bool = False,
          metadata: str = "") -> dict:
    if not (config.LIVEKIT_URL and config.LIVEKIT_API_KEY and config.LIVEKIT_API_SECRET):
        raise HTTPException(503, "livekit_not_configured")
    now = int(time.time())
    claims = {
        "iss": config.LIVEKIT_API_KEY, "sub": identity, "name": name, "nbf": now - 10,
        "exp": now + 6 * 3600, "metadata": metadata,
        "video": {"room": room, "roomJoin": True, "canSubscribe": True, "canPublish": publish,
                  "canPublishData": True, "hidden": hidden},
    }
    return {"url": config.LIVEKIT_URL, "token": jwt.encode(claims, config.LIVEKIT_API_SECRET, algorithm="HS256"),
            "identity": identity, "room": room}
