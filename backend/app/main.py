"""VoxHire — three-phase hiring pipeline API."""
import asyncio
import logging
import re
import threading
from contextlib import asynccontextmanager

from fastapi import FastAPI
from sqlalchemy import select

from . import bank, config, events, services
from .db import Base, SessionLocal, engine
from .entities import User
from .routes import auth, candidate, hr, orchestrator, recommendations, reports, room
from .security import hash_password, verify_password

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("main")


def hide_tokens(record: logging.LogRecord) -> bool:
    """Links and streams carry their token in the query: keep it out of uvicorn's access log."""
    if isinstance(record.args, tuple):
        record.args = tuple(re.sub(r"([?&](?:t|i|token)=)[^&\s]+", r"\1***", a) if isinstance(a, str) else a
                            for a in record.args)
    return True


logging.getLogger("uvicorn.access").addFilter(hide_tokens)


def ensure_hr():
    """The ONE HR account (SOW-02 §2.1). Never creates a second one."""
    with SessionLocal() as db:
        if db.scalars(select(User)).first() is None:
            db.add(User(email=config.HR_EMAIL.lower(), name=config.HR_NAME, password_hash=hash_password(config.HR_PASSWORD)))
            db.commit()
            log.info("created the HR account %s", config.HR_EMAIL)
            return
        # Operator fixed a default HR_PASSWORD after the first start: replace only a still-default stored password
        hr = db.scalars(select(User)).first()
        # An empty/whitespace HR_PASSWORD (HR_PASSWORD= in .env) must never become the password
        env_usable = bool(config.HR_PASSWORD.strip()) and config.HR_PASSWORD not in config.DEFAULT_HR_PASSWORDS
        if env_usable and any(verify_password(p, hr.password_hash) for p in config.DEFAULT_HR_PASSWORDS):
            hr.password_hash = hash_password(config.HR_PASSWORD)
            db.commit()
            log.info("the HR account still had a default password; replaced it with HR_PASSWORD")


def hr_password_is_default() -> bool:
    """True when the stored HR password still matches a shipped default (never returns the secret)."""
    with SessionLocal() as db:
        hr = db.scalars(select(User)).first()
        return hr is not None and any(verify_password(p, hr.password_hash) for p in config.DEFAULT_HR_PASSWORDS)


@asynccontextmanager
async def lifespan(_app):
    if unsafe := config.unsafe_public_defaults():
        raise RuntimeError("refusing to start: default " + ", ".join(unsafe) + " on a public URL")
    Base.metadata.create_all(engine)
    ensure_hr()
    # After ensure_hr: the env HR_PASSWORD is only a seed, the stored hash is what protects the account
    if config.PUBLIC_URL.startswith("https://") and hr_password_is_default():
        raise RuntimeError("refusing to start: the HR account still has a default password on a public URL "
                               "— set HR_PASSWORD in .env to a non-default value and restart")
    if config.BANK_SYNC_ON_STARTUP:
        with SessionLocal() as db:
            bank.sync(db)
    events.bind_loop(asyncio.get_running_loop())
    stop = threading.Event()
    threading.Thread(target=services.sweeper_loop, args=(stop,), daemon=True).start()
    yield
    stop.set()


app = FastAPI(title="VoxHire", lifespan=lifespan)
for r in (auth.router, hr.router, hr.sse, candidate.router, room.router, reports.router, reports.media, orchestrator.router,
          recommendations.router):
    app.include_router(r)


@app.get("/api/health")
def health():
    return {"ok": True}


@app.get("/api/config")
def public_config():
    return config.public()
