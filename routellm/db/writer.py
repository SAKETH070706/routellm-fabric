"""Async batched DB writer for requests, decisions, and model_calls."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any

logger = logging.getLogger(__name__)


class AsyncBatchedWriter:
    """Queues ORM records and flushes them in batches without blocking responses."""

    def __init__(
        self,
        flush_fn: Callable[[list[Any]], Awaitable[None]],
        batch_size: int = 32,
        flush_interval_s: float = 0.5,
    ) -> None:
        self._flush_fn = flush_fn
        self._batch_size = batch_size
        self._flush_interval_s = flush_interval_s
        self._queue: asyncio.Queue[Any] = asyncio.Queue()
        self._task: asyncio.Task[None] | None = None
        self._stopped = False

    def start(self) -> None:
        if self._task is None:
            self._stopped = False
            self._task = asyncio.create_task(self._run())

    def enqueue(self, *records: Any) -> None:
        for rec in records:
            self._queue.put_nowait(rec)

    async def flush(self) -> int:
        batch: list[Any] = []
        while not self._queue.empty() and len(batch) < self._batch_size:
            batch.append(self._queue.get_nowait())
        if batch:
            try:
                await self._flush_fn(batch)
            except Exception:
                for rec in batch:
                    self._queue.put_nowait(rec)
                raise
        return len(batch)

    async def _run(self) -> None:
        while not self._stopped:
            await asyncio.sleep(self._flush_interval_s)
            while not self._queue.empty():
                try:
                    await self.flush()
                except Exception:
                    logger.exception("AsyncBatchedWriter flush failed; retrying next interval")
                    break

    async def shutdown(self) -> None:
        self._stopped = True
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
        while not self._queue.empty():
            await self.flush()


async def flush_ordered_records(session: Any, batch: list[Any]) -> None:
    """Flush parent RequestRecord rows before dependent Decision/ModelCall rows."""
    from routellm.db.models import RequestRecord

    parents = [rec for rec in batch if isinstance(rec, RequestRecord)]
    dependents = [rec for rec in batch if not isinstance(rec, RequestRecord)]
    if parents:
        session.add_all(parents)
        await session.flush()
    if dependents:
        session.add_all(dependents)
        await session.flush()
    await session.commit()
