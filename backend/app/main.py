"""VoxHire — three-phase hiring pipeline API."""
import asyncio
import logging
import threading
from contextlib import asynccontextmanager

from fastapi import FastAPI
from sqlalchemy import select

from . import bank, config, events, services
from .db import Base, SessionLocal, engine
from .entities import User
from .routes import auth, candidate, hr, orchestrator, reports, room
from .security import hash_password

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("main")


def ensure_hr():
    """The ONE HR account (SOW-02 §2.1). Never creates a second one."""
    with SessionLocal() as db:
        if db.scalars(select(User)).first() is None:
            db.add(User(email=config.HR_EMAIL.lower(), name=config.HR_NAME, password_hash=hash_password(config.HR_PASSWORD)))
            db.commit()
            log.info("created the HR account %s", config.HR_EMAIL)


@asynccontextmanager
async def lifespan(_app):
    if unsafe := config.unsafe_public_defaults():
        raise RuntimeError("refusing to start: default " + ", ".join(unsafe) + " on a public URL")
    Base.metadata.create_all(engine)
    ensure_hr()
    if config.BANK_SYNC_ON_STARTUP:
        with SessionLocal() as db:
            bank.sync(db)
    events.bind_loop(asyncio.get_running_loop())
    stop = threading.Event()
    threading.Thread(target=services.sweeper_loop, args=(stop,), daemon=True).start()
    yield
    stop.set()


app = FastAPI(title="VoxHire", lifespan=lifespan)
for r in (auth.router, hr.router, hr.sse, candidate.router, room.router, reports.router, reports.media, orchestrator.router):
    app.include_router(r)


@app.get("/api/health")
def health():
    return {"ok": True}


@app.get("/api/config")
def public_config():
    return config.public()
