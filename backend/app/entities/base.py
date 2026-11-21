"""Shared column helpers for every entity."""
import uuid
from datetime import datetime, timezone

from sqlalchemy import DateTime


def now() -> datetime:
    return datetime.now(timezone.utc)


def uid() -> str:
    return str(uuid.uuid4())


TS = DateTime(timezone=True)  # every timestamp is timestamptz (UTC)
