import asyncio

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.app import config, db as dbmod, main, services
from backend.app.entities import User
from backend.app.security import hash_password


@pytest.mark.parametrize("url,secret,pw,expected", [
    ("https://x.ts.net", "dev-secret-change-me", "s3cret-long", ["JWT_SECRET"]),
    ("https://x.ts.net", "change-me", "voxhire123", ["JWT_SECRET"]),
    ("https://x.ts.net", "a-real-secret", "s3cret-long", []),
    ("http://localhost:5180", "dev-secret-change-me", "voxhire123", []),
])
def test_unsafe_public_defaults(monkeypatch, url, secret, pw, expected):
    monkeypatch.setattr(config, "PUBLIC_URL", url)
    monkeypatch.setattr(config, "JWT_SECRET", secret)
    monkeypatch.setattr(config, "HR_PASSWORD", pw)
    assert config.unsafe_public_defaults() == expected


@pytest.fixture
def boot(monkeypatch):
    """Runs the real lifespan against an in-memory DB; returns start(stored_password) -> None or raises."""
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Session = sessionmaker(bind=engine, expire_on_commit=False)
    monkeypatch.setattr(main, "engine", engine)
    monkeypatch.setattr(main, "SessionLocal", Session)
    monkeypatch.setattr(services, "sweeper_loop", lambda stop: None)
    monkeypatch.setattr(config, "BANK_SYNC_ON_STARTUP", False)
    monkeypatch.setattr(config, "JWT_SECRET", "a-real-secret")

    def start(stored=None):
        dbmod.Base.metadata.create_all(engine)
        if stored is not None:
            with Session() as db:
                db.add(User(email="hr@x.io", name="HR", password_hash=hash_password(stored)))
                db.commit()

        async def run():
            async with main.lifespan(main.app):
                pass
        asyncio.run(run())
    return start


def test_public_start_refused_when_stored_hr_password_is_default(monkeypatch, boot):
    monkeypatch.setattr(config, "PUBLIC_URL", "https://x.ts.net")
    with pytest.raises(RuntimeError, match="HR account") as e:
        boot("voxhire123")
    assert "voxhire123" not in str(e.value)


def test_public_start_refused_on_fresh_db_seeded_with_default(monkeypatch, boot):
    monkeypatch.setattr(config, "PUBLIC_URL", "https://x.ts.net")
    monkeypatch.setattr(config, "HR_PASSWORD", "change-me")
    with pytest.raises(RuntimeError, match="HR account"):
        boot()


def test_public_start_ok_when_hr_changed_password_but_env_still_default(monkeypatch, boot):
    monkeypatch.setattr(config, "PUBLIC_URL", "https://x.ts.net")
    monkeypatch.setattr(config, "HR_PASSWORD", "voxhire123")
    boot("a-long-new-password")


def test_local_start_never_refused_for_default_password(monkeypatch, boot):
    monkeypatch.setattr(config, "PUBLIC_URL", "http://localhost:5180")
    boot("voxhire123")


def _stored_hash(session_factory=None):
    with main.SessionLocal() as db:
        return db.scalars(main.select(User)).first().password_hash


def test_non_default_env_password_replaces_still_default_stored_password(monkeypatch, boot):
    from backend.app.security import verify_password
    monkeypatch.setattr(config, "PUBLIC_URL", "https://x.ts.net")
    monkeypatch.setattr(config, "HR_PASSWORD", "a-real-env-password")
    boot("voxhire123")
    stored = _stored_hash()
    assert verify_password("a-real-env-password", stored)
    assert not verify_password("voxhire123", stored)


def test_password_changed_in_ui_wins_over_env(monkeypatch, boot):
    monkeypatch.setattr(config, "PUBLIC_URL", "https://x.ts.net")
    monkeypatch.setattr(config, "HR_PASSWORD", "another-env-password")
    boot("a-long-new-password")
    from backend.app.security import verify_password
    stored = _stored_hash()
    assert verify_password("a-long-new-password", stored)
    assert not verify_password("another-env-password", stored)


def test_public_start_still_refused_when_env_and_stored_are_default(monkeypatch, boot):
    monkeypatch.setattr(config, "PUBLIC_URL", "https://x.ts.net")
    monkeypatch.setattr(config, "HR_PASSWORD", "change-me")
    with pytest.raises(RuntimeError, match="HR_PASSWORD") as e:
        boot("voxhire123")
    assert "voxhire123" not in str(e.value) and "change-me" not in str(e.value)


@pytest.mark.parametrize("empty", ["", "   "])
def test_empty_env_password_never_replaces_default_stored_password(monkeypatch, boot, empty):
    from backend.app.security import verify_password
    monkeypatch.setattr(config, "PUBLIC_URL", "https://x.ts.net")
    monkeypatch.setattr(config, "HR_PASSWORD", empty)
    with pytest.raises(RuntimeError, match="HR_PASSWORD"):
        boot("voxhire123")
    stored = _stored_hash()
    assert verify_password("voxhire123", stored)
    assert not verify_password(empty, stored)
