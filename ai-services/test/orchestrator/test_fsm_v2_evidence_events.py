"""v2 evidence events: ``proctor_checkpoints`` (silent marks), ``worker_closed``, ``recording_ready`` (spec 5.1, 5.2, 6.3).

Marks are silent: no ``Say``, no state change, no HR notice. A recording URL is stored for wave 3 and never shown."""

import pytest
from pydantic import ValidationError

from app.contracts import (
    EVENT_ADAPTER,
    EXTERNAL_EVENTS,
    ProctorCheckpoint,
    ProctorCheckpoints,
    RecordingComposite,
    RecordingReady,
    RecordingTrack,
    WorkerClosed,
)
from app.orchestrator.api.auth import BACKEND_EVENTS_V2, WORKER_EVENTS_V2
from app.orchestrator.fsm import transition
from app.orchestrator.store.sessions import BACKEND_EVENTS
from test.orchestrator.factories import RULES, S, V2_T0, at_state, v2_ctx

SID = "s-screening"
NOW = V2_T0 + 1  # inside the join window of a scheduled context: no deadline fires before the handler
COMPOSITE_URL = "https://rec.example/composite-SECRET.mp4"
TRACK_URL = "https://rec.example/track-SECRET.ogg"


def cp(kind="gaze_away", start=754.2, end=757.9, *, session_id=SID, n=6, superseded_by=None, cid=None):
    start_ts = V2_T0 + start
    return ProctorCheckpoint(
        checkpoint_id=cid or f"{SID}:{kind}:{start_ts:.3f}", session_id=session_id, kind=kind, start_ts=start_ts,
        end_ts=V2_T0 + end, start_s=start, end_s=end, n_signals=n, superseded_by=superseded_by, note="mẫu cố định")


def marks(*cps, ts=NOW) -> ProctorCheckpoints:
    return ProctorCheckpoints(ts=ts, checkpoints=list(cps))


def _step(ctx, event):
    step = transition(ctx, event, RULES)
    assert step.rejected is None, step.rejected
    return step


def _rejected(ctx, event) -> str:
    step = transition(ctx, event, RULES)
    assert step.rejected is not None, f"{event.type} was accepted"
    assert step.ctx.proctor_checkpoints == ctx.proctor_checkpoints
    assert step.ctx.worker_closed == ctx.worker_closed and step.ctx.recording == ctx.recording
    assert step.ctx.state == ctx.state
    return step.rejected


def _in(state):
    return v2_ctx().model_copy(update={"state": state, "deadline": None})


def _recording(**over) -> RecordingReady:
    fields = dict(
        ts=NOW, composite=RecordingComposite(url=COMPOSITE_URL, started_at=V2_T0 - 5),
        tracks=[RecordingTrack(role="candidate", identity="cand-1", name="An", url=TRACK_URL, started_at=V2_T0 - 4),
                RecordingTrack(role="interviewer", identity="iv-s-1-1", name="Bich", url=TRACK_URL + "2",
                               started_at=V2_T0 - 3)])
    return RecordingReady(**{**fields, **over})


# ---------------------------------------------------------------------------
# contracts + registration
# ---------------------------------------------------------------------------


def test_new_events_are_parsed_and_registered_by_sender():
    pc = EVENT_ADAPTER.validate_python({"type": "proctor_checkpoints", "ts": 1.0,
                                        "checkpoints": [cp().model_dump()]})
    wc = EVENT_ADAPTER.validate_python({"type": "worker_closed", "ts": 1.0, "job_id": "AJ_x-1.2"})
    rr = EVENT_ADAPTER.validate_python({"type": "recording_ready", "ts": 1.0, **_recording().model_dump(exclude={"ts"})})
    assert isinstance(pc, ProctorCheckpoints) and isinstance(wc, WorkerClosed) and isinstance(rr, RecordingReady)
    assert {"proctor_checkpoints", "worker_closed", "recording_ready"} <= EXTERNAL_EVENTS
    assert "recording_ready" in BACKEND_EVENTS and "recording_ready" in BACKEND_EVENTS_V2  # F21: the BE sends it
    assert not {"proctor_checkpoints", "worker_closed"} & BACKEND_EVENTS  # the worker sends these
    assert {"proctor_checkpoints", "worker_closed"} <= WORKER_EVENTS_V2


def test_old_proctor_checkpoint_shape_still_parses():
    old = ProctorCheckpoint(checkpoint_id="i:gaze:1.000", kind="gaze", start_ts=1.0, end_ts=2.0, start_s=0.0, end_s=1.0)
    assert old.session_id is None and old.superseded_by is None


@pytest.mark.parametrize("body", [
    {"checkpoints": []},
    {"checkpoints": [cp().model_dump()] * 101},
])
def test_checkpoint_list_bounds(body):
    with pytest.raises(ValidationError):
        EVENT_ADAPTER.validate_python({"type": "proctor_checkpoints", "ts": 1.0, **body})


@pytest.mark.parametrize("job_id", ["", "-x", "a b", "a" * 129, "a/b"])
def test_worker_closed_job_id_pattern(job_id):
    with pytest.raises(ValidationError):
        WorkerClosed(ts=1.0, job_id=job_id)


def test_recording_url_must_be_http():
    for bad in ("ftp://x/y", "javascript:alert(1)", "file:///etc/passwd", "rec.example/a", "", "https://" + "a" * 2050):
        with pytest.raises(ValidationError):
            RecordingComposite(url=bad, started_at=1.0)
    with pytest.raises(ValidationError):
        RecordingTrack(role="candidate", identity="c", name="n", url="gopher://x", started_at=1.0)
    RecordingComposite(url="http://rec.example/a", started_at=1.0)
    RecordingComposite(url="https://rec.example/a?sig=1", started_at=1.0)


def test_recording_role_and_track_count():
    with pytest.raises(ValidationError):
        RecordingTrack(role="hr", identity="c", name="n", url="https://x/y", started_at=1.0)
    track = _recording().tracks[0]
    _recording(tracks=[track] * 20)
    with pytest.raises(ValidationError):
        _recording(tracks=[track] * 21)


# ---------------------------------------------------------------------------
# proctor_checkpoints
# ---------------------------------------------------------------------------


def test_checkpoints_upsert_by_id_and_keep_first_order():
    a, b, c = cp("gaze_away", 10, 14), cp("tab_switch", 20, 22), cp("paste", 30, 31)
    ctx = _step(v2_ctx(), marks(a, b)).ctx
    assert [x.checkpoint_id for x in ctx.proctor_checkpoints] == [a.checkpoint_id, b.checkpoint_id]
    longer = a.model_copy(update={"end_s": 19.0, "end_ts": V2_T0 + 19.0, "n_signals": 9})
    ctx = _step(ctx, marks(c, longer)).ctx
    assert [x.checkpoint_id for x in ctx.proctor_checkpoints] == [a.checkpoint_id, b.checkpoint_id, c.checkpoint_id]
    assert ctx.proctor_checkpoints[0] == longer  # updated in place, first position kept
    assert ctx.proctor_checkpoints[1] == b


def test_one_event_can_repeat_an_id_last_one_wins():
    a = cp("gaze_away", 10, 14)
    ctx = _step(v2_ctx(), marks(a, a.model_copy(update={"n_signals": 7}))).ctx
    assert len(ctx.proctor_checkpoints) == 1 and ctx.proctor_checkpoints[0].n_signals == 7


def test_superseded_checkpoint_is_stored_with_its_pointer():
    keep, merged = cp("gaze_away", 10, 14), cp("gaze_away", 16, 18)
    ctx = _step(v2_ctx(), marks(keep, merged)).ctx
    ctx = _step(ctx, marks(merged.model_copy(update={"superseded_by": keep.checkpoint_id}))).ctx
    assert len(ctx.proctor_checkpoints) == 2
    assert ctx.proctor_checkpoints[1].superseded_by == keep.checkpoint_id
    assert ctx.proctor_checkpoints[0].superseded_by is None


def test_a_mark_is_silent_and_changes_nothing_else():
    ctx = v2_ctx().model_copy(update={"state": S.in_qa, "deadline": V2_T0 + 900})
    step = _step(ctx, marks(cp()))
    assert step.effects == []  # no Say, no NotifyHr, nothing
    assert step.ctx.state == S.in_qa and step.ctx.deadline == ctx.deadline
    assert step.ctx.model_dump(exclude={"proctor_checkpoints"}) == ctx.model_dump(exclude={"proctor_checkpoints"})


def test_checkpoint_of_another_session_rejects_the_event():
    good = cp("gaze_away", 10, 14)
    other_id = cp("tab_switch", 20, 22, cid="other-session:tab_switch:20.000")
    other_sid = cp("paste", 30, 31, session_id="other-session")
    for bad in (other_id, other_sid):
        _rejected(v2_ctx(), marks(good, bad))  # the good one is not kept either
    ctx = _step(v2_ctx(), marks(good)).ctx
    assert _rejected(ctx, marks(good, other_id))


def test_checkpoint_id_needs_the_session_prefix_with_colon():
    sneaky = cp("gaze_away", 10, 14, cid=f"{SID}x:gaze_away:1.000", session_id=None)
    _rejected(v2_ctx(), marks(sneaky))
    no_session = cp("gaze_away", 10, 14, session_id=None)  # session_id is optional
    assert _step(v2_ctx(), marks(no_session)).ctx.proctor_checkpoints == [no_session]


def test_v1_session_rejects_checkpoints():
    assert "v2" in transition(at_state(S.in_qa), marks(cp()), RULES).rejected


@pytest.mark.parametrize("state", [S.scheduled, S.precheck, S.in_quiz, S.in_qa, S.in_coding, S.in_closing, S.disconnected,
                                   S.awaiting_hr, S.evaluating, S.awaiting_review, S.completed, S.failed, S.canceled])
def test_checkpoints_accepted_in_every_state(state):
    ctx = _in(state)
    step = _step(ctx, marks(cp()))
    assert step.ctx.state == state and len(step.ctx.proctor_checkpoints) == 1 and step.effects == []


def test_checkpoints_accepted_in_scheduled_and_completed():
    for state in (S.scheduled, S.completed):
        assert len(_step(_in(state), marks(cp())).ctx.proctor_checkpoints) == 1


def test_more_than_1000_new_checkpoints_rejects_the_event():
    ctx = v2_ctx()
    for block in range(10):
        ctx = _step(ctx, marks(*[cp("k", block * 100 + i, block * 100 + i + 0.5) for i in range(100)])).ctx
    assert len(ctx.proctor_checkpoints) == 1000
    extra = cp("k", 5000, 5001)
    assert _rejected(ctx, marks(extra)) == "too many checkpoints"
    again = ctx.proctor_checkpoints[3].model_copy(update={"n_signals": 99})  # an update is not a new mark
    assert _step(ctx, marks(again)).ctx.proctor_checkpoints[3].n_signals == 99
    assert len(_step(ctx, marks(again)).ctx.proctor_checkpoints) == 1000


# ---------------------------------------------------------------------------
# worker_closed
# ---------------------------------------------------------------------------


def test_worker_closed_is_recorded_once_per_job():
    ctx = _step(v2_ctx(), WorkerClosed(ts=NOW, job_id="AJ_1")).ctx
    assert [(w.job_id, w.at) for w in ctx.worker_closed] == [("AJ_1", NOW)]
    ctx = _step(ctx, WorkerClosed(ts=NOW + 5, job_id="AJ_1")).ctx
    ctx = _step(ctx, WorkerClosed(ts=NOW + 9, job_id="AJ_2")).ctx
    assert [(w.job_id, w.at) for w in ctx.worker_closed] == [("AJ_1", NOW), ("AJ_2", NOW + 9)]


def test_worker_closed_keeps_the_50_newest_and_is_silent_in_every_state():
    ctx = v2_ctx()
    for i in range(55):
        step = _step(ctx, WorkerClosed(ts=NOW + i, job_id=f"AJ_{i}"))
        assert step.effects == []
        ctx = step.ctx
    assert [w.job_id for w in ctx.worker_closed] == [f"AJ_{i}" for i in range(5, 55)]
    for state in (S.scheduled, S.in_qa, S.evaluating, S.completed, S.canceled):
        step = _step(_in(state), WorkerClosed(ts=NOW, job_id="AJ_x"))
        assert step.ctx.state == state and step.effects == []


def test_worker_closed_in_a_v1_session_is_rejected():
    assert transition(at_state(S.in_qa), WorkerClosed(ts=NOW, job_id="AJ_1"), RULES).rejected


# ---------------------------------------------------------------------------
# recording_ready
# ---------------------------------------------------------------------------


def test_recording_ready_only_while_evaluating_or_completed():
    for state in (S.evaluating, S.completed):
        step = _step(_in(state), _recording())
        assert step.ctx.state == state and step.effects == []
        assert step.ctx.recording.composite.url == COMPOSITE_URL
        assert [t.role for t in step.ctx.recording.tracks] == ["candidate", "interviewer"]
    for state in (S.scheduled, S.precheck, S.in_qa, S.in_coding, S.disconnected, S.awaiting_hr, S.awaiting_review,
                  S.failed, S.canceled):
        reason = _rejected(_in(state), _recording())
        assert COMPOSITE_URL not in reason and TRACK_URL not in reason


def test_a_newer_recording_replaces_the_stored_one():
    ctx = _step(_in(S.evaluating), _recording()).ctx
    newer = _recording(ts=NOW + 60, composite=RecordingComposite(url="https://rec.example/new.mp4", started_at=V2_T0), tracks=[])
    ctx = _step(ctx, newer).ctx
    assert ctx.recording.composite.url == "https://rec.example/new.mp4" and ctx.recording.tracks == []
    assert ctx.recording.received_at == NOW + 60


def test_recording_is_not_a_live_field_and_survives_a_reschedule_reset():
    from app.orchestrator.fsm import LIVE_FIELDS
    assert not {"recording", "proctor_checkpoints", "worker_closed"} & set(LIVE_FIELDS)


def test_recording_ready_in_a_v1_session_is_rejected():
    v1 = at_state(S.in_qa).model_copy(update={"state": S.evaluating, "deadline": None})
    assert v1.spec is None and transition(v1, _recording(), RULES).rejected


def test_recording_url_is_not_in_the_repr():
    rec = _recording()
    assert "SECRET" not in repr(rec) and "SECRET" not in repr(rec.composite) and "SECRET" not in repr(rec.tracks[0])
