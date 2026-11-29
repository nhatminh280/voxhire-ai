"""Builders for risk brain tests: a fake event log on a 1-hour session with full coverage."""
from app.proctor.risk import assess
from app.proctor.risk_models import RiskEvent, RiskRequest

T0 = 1_700_000_000.0
HOUR = 3600.0


def ev(kind, at, dur=0.0, id=None, **kw):
    """Event starting `at` seconds after T0, lasting `dur`. Extra kwargs: source, counted, review_status, details..."""
    return RiskEvent(
        id=id or f"{kind}-{int(at)}", kind=kind, started_at=T0 + at, ended_at=T0 + at + dur, **kw
    )


def marker():
    """What the frontend sends at the start of every browser proctor run (uncounted device snapshot)."""
    return ev("device_change", 0, id="inventory", counted=False, details={"inventory": True})


def req(events=(), browser=True, **kw):
    """A request with full coverage by default (browser proctor ran, server checked the video); override any field.
    `browser=False` leaves out the start-of-run marker."""
    base = dict(
        phase="oa", language="vi", started_at=T0, ended_at=T0 + HOUR, ai_assist=True, server_checked=True,
        recording_parts=[{"started_at": T0, "ended_at": T0 + HOUR}],
    )
    base.update(kw)
    return RiskRequest(events=([marker()] if browser else []) + list(events), **base)


def run(events=(), **kw):
    return assess(req(events, **kw))


def rules(result):
    return [f.rule for f in result.findings]
