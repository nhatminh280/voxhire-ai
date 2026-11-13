"""R7: the proctoring count lives in the room metadata, so a reload (new worker job) keeps it.

Fakes only: no LiveKit server is ever called. Logs carry no metadata content.
"""

import json
import logging
import math
from types import SimpleNamespace

import pytest
from livekit import api as lk_api

from app.agents.interview.room_counter import (
    merged_metadata,
    persist_count,
    persist_value,
    read_count,
    read_float,
)

KEY = "proctor_episodes"


# ---------- pure helpers ----------

@pytest.mark.parametrize(
    "metadata",
    [None, "", "not json", "[]", "3", "null", json.dumps({KEY: "x"}), json.dumps({KEY: None}),
     json.dumps({KEY: True}), json.dumps({KEY: -2}), json.dumps({KEY: 2.5}), json.dumps({"a": 1})],
)
def test_read_count_tolerates_bad_metadata(metadata):
    assert read_count(metadata) == 0


def test_read_count_reads_the_saved_number():
    assert read_count(json.dumps({"a": 1, KEY: 4})) == 4
    assert read_count(json.dumps({"n": 7}), key="n") == 7


def test_merged_metadata_keeps_backend_keys():
    backend = {"interview_id": "iv-1", "config": {"language": "vi"}, KEY: 1}
    out = json.loads(merged_metadata(json.dumps(backend), 3))
    assert out == {"interview_id": "iv-1", "config": {"language": "vi"}, KEY: 3}


@pytest.mark.parametrize("metadata", [None, "", "not json", "[1]", "7"])
def test_merged_metadata_without_an_object_starts_fresh(metadata):
    assert json.loads(merged_metadata(metadata, 2)) == {KEY: 2}


def test_merged_metadata_warns_on_a_non_object(caplog):
    with caplog.at_level(logging.WARNING):
        merged_metadata("secret-looking-text", 2)
    assert caplog.records and "secret-looking-text" not in caplog.text
    caplog.clear()
    with caplog.at_level(logging.WARNING):
        merged_metadata(None, 2)  # the normal fresh room: nothing to warn about
    assert not caplog.records


class _Api:
    def __init__(self, exc: Exception | None = None) -> None:
        self.calls: list = []
        self.exc = exc
        self.room = SimpleNamespace(update_room_metadata=self._update)

    async def _update(self, request):
        self.calls.append(request)
        if self.exc:
            raise self.exc
        return None


async def test_persist_count_updates_the_room_metadata():
    api = _Api()
    await persist_count(api, "room-1", json.dumps({"a": 1}), 2)
    (request,) = api.calls
    assert isinstance(request, lk_api.UpdateRoomMetadataRequest)
    assert request.room == "room-1"
    assert json.loads(request.metadata) == {"a": 1, KEY: 2}


@pytest.mark.parametrize(
    "exc", [RuntimeError("network down"), PermissionError("no grant"), lk_api.TwirpError("not_found", "room gone", status=404)]
)
async def test_persist_count_swallows_errors(exc, caplog):
    with caplog.at_level(logging.WARNING):
        await persist_count(_Api(exc), "room-1", None, 2)  # must not raise
    assert caplog.records


async def test_persist_count_swallows_a_broken_api():
    await persist_count(SimpleNamespace(), "room-1", None, 2)  # no .room at all


# ---------- proctor_t0: a float saved next to the other keys ----------

T0 = "proctor_t0"


@pytest.mark.parametrize(
    "metadata", [None, "", "not json", "[1]", "{}", '{"proctor_t0": "5"}', '{"proctor_t0": true}',
                 '{"proctor_t0": 0}', '{"proctor_t0": -3}', '{"proctor_t0": null}']
)
def test_read_float_tolerates_bad_metadata(metadata):
    assert read_float(metadata, T0) is None


def test_read_float_reads_the_saved_number():
    assert read_float(json.dumps({T0: 1700000000.25, "a": 1}), T0) == 1700000000.25
    assert read_float(json.dumps({T0: 1000}), T0) == 1000.0
    assert read_float('{"proctor_t0": NaN}', T0) is None  # python's json accepts NaN; it is not a time
    assert not math.isnan(read_float('{"proctor_t0": 5}', T0))


async def test_persist_value_keeps_the_other_keys():
    api = _Api()
    await persist_value(api, "room-1", json.dumps({"a": 1}), T0, 1234.5)
    (request,) = api.calls
    assert request.room == "room-1"
    assert json.loads(request.metadata) == {"a": 1, T0: 1234.5}


async def test_persist_value_swallows_errors(caplog):
    with caplog.at_level(logging.WARNING):
        await persist_value(_Api(RuntimeError("network down")), "room-1", None, T0, 1.0)  # must not raise
    assert caplog.records
    await persist_value(SimpleNamespace(), "room-1", None, T0, 1.0)  # no .room at all
