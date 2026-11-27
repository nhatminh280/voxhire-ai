"""Checkpoint saver split into shards, each with its own lock (final review I3, Task 10 load concern).

``PostgresSaver`` holds one ``threading.Lock`` for the whole of every read and write, (de)serialising the ctx
included, so with one saver the checkpoint I/O of every session of the process runs one call at a time: when about 100
sessions end together, a live candidate waits seconds for the AI's reply (``do-tai-dot-3.md`` §4.2).
``ShardedSaver`` holds ``ORCH_SAVER_SHARDS`` savers over the same pool (the same tables) and sends every call of a
thread (a session) to one of them, picked by a stable hash of its id: a session's calls keep their order, and sessions
on different shards stop queuing behind each other. Only LangGraph's public saver API is used. The shards share one
store, so the shard count can change between restarts; a call that names no thread goes to the first shard.
"""

from __future__ import annotations

import copy
import zlib
from collections.abc import AsyncIterator, Collection, Iterator, Mapping, Sequence
from typing import Any

from langgraph.checkpoint.base import (
    BaseCheckpointSaver,
    ChannelVersions,
    Checkpoint,
    CheckpointMetadata,
    CheckpointTuple,
)


def shard_of(thread_id: str, shards: int) -> int:
    """The shard of ``thread_id``: the same in every process (``hash`` of a ``str`` is not)."""
    return zlib.crc32(thread_id.encode("utf-8")) % shards


class ShardedSaver(BaseCheckpointSaver):
    """Every call of one thread goes to ``shards[shard_of(thread_id, len(shards))]``; the shards share one store."""

    def __init__(self, shards: Sequence[BaseCheckpointSaver]) -> None:
        if not shards:
            raise ValueError("a sharded saver needs at least one shard")
        super().__init__(serde=shards[0].serde)
        self.shards = list(shards)

    def _for(self, config: Mapping[str, Any] | None) -> BaseCheckpointSaver:
        thread_id = ((config or {}).get("configurable") or {}).get("thread_id")
        return self.shards[0] if thread_id is None else self.shards[shard_of(str(thread_id), len(self.shards))]

    def _for_thread(self, thread_id: str) -> BaseCheckpointSaver:
        return self.shards[shard_of(thread_id, len(self.shards))]

    @property
    def config_specs(self) -> list:
        return self.shards[0].config_specs

    def with_allowlist(self, extra_allowlist: Collection[tuple[str, ...]]) -> "ShardedSaver":
        """As ``BaseCheckpointSaver.with_allowlist`` (a graph compile calls it): a shallow clone whose shards are the
        shards' own clones, so each keeps its lock."""
        shards = [s.with_allowlist(extra_allowlist) for s in self.shards]
        if all(new is old for new, old in zip(shards, self.shards)):
            return self
        clone = copy.copy(self)
        clone.shards = shards
        clone.serde = shards[0].serde
        return clone

    # ----- sync -------------------------------------------------------------------------------------------

    def get_tuple(self, config: Any) -> CheckpointTuple | None:
        return self._for(config).get_tuple(config)

    def list(self, config: Any, *, filter: dict[str, Any] | None = None, before: Any = None,
             limit: int | None = None) -> Iterator[CheckpointTuple]:
        return self._for(config).list(config, filter=filter, before=before, limit=limit)

    def put(self, config: Any, checkpoint: Checkpoint, metadata: CheckpointMetadata,
            new_versions: ChannelVersions) -> Any:
        return self._for(config).put(config, checkpoint, metadata, new_versions)

    def put_writes(self, config: Any, writes: Sequence[tuple[str, Any]], task_id: str, task_path: str = "") -> None:
        return self._for(config).put_writes(config, writes, task_id, task_path)

    def delete_thread(self, thread_id: str) -> None:
        return self._for_thread(thread_id).delete_thread(thread_id)

    def get_delta_channel_history(self, *, config: Any, channels: Sequence[str]) -> Mapping[str, Any]:
        return self._for(config).get_delta_channel_history(config=config, channels=channels)

    def get_next_version(self, current: Any, channel: None) -> Any:
        return self.shards[0].get_next_version(current, channel)

    # ----- async (``PostgresSaver`` has none; delegated all the same) -------------------------------------

    async def aget_tuple(self, config: Any) -> CheckpointTuple | None:
        return await self._for(config).aget_tuple(config)

    async def alist(self, config: Any, *, filter: dict[str, Any] | None = None, before: Any = None,
                    limit: int | None = None) -> AsyncIterator[CheckpointTuple]:
        async for item in self._for(config).alist(config, filter=filter, before=before, limit=limit):
            yield item

    async def aput(self, config: Any, checkpoint: Checkpoint, metadata: CheckpointMetadata,
                   new_versions: ChannelVersions) -> Any:
        return await self._for(config).aput(config, checkpoint, metadata, new_versions)

    async def aput_writes(self, config: Any, writes: Sequence[tuple[str, Any]], task_id: str,
                          task_path: str = "") -> None:
        return await self._for(config).aput_writes(config, writes, task_id, task_path)

    async def adelete_thread(self, thread_id: str) -> None:
        return await self._for_thread(thread_id).adelete_thread(thread_id)
