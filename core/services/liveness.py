"""Which jobs some web process is working on right now.

A job inside the web server ends with it, without a word. While it runs it keeps a
short-lived key in the shared cache: a job that is not over and has no key has lost
its process.
"""

import asyncio
import logging
from contextlib import asynccontextmanager
from typing import AsyncIterator, Iterable, Set

from asgiref.sync import sync_to_async
from django.core.cache import cache

logger = logging.getLogger(__name__)


class Liveness:
    """The running jobs of one kind, by primary key."""

    def __init__(self, kind: str, *, heartbeat_seconds: int, live_seconds: int):
        self._kind = kind
        self._heartbeat_seconds = heartbeat_seconds
        self._live_seconds = live_seconds

    @asynccontextmanager
    async def executing(self, pk: int) -> AsyncIterator[None]:
        """Mark the job live for as long as the block runs."""
        heartbeat = asyncio.create_task(self._beat(pk))
        try:
            yield
        finally:
            heartbeat.cancel()

    def running(self, pks: Iterable[int]) -> Set[int]:
        keys = {self._key(pk): pk for pk in pks}
        return {keys[key] for key in cache.get_many(list(keys))}

    def _key(self, pk: int) -> str:
        return f"{self._kind}_live:{pk}"

    def _mark(self, pk: int) -> None:
        cache.set(self._key(pk), True, self._live_seconds)

    async def _beat(self, pk: int) -> None:
        # Redis I/O must not queue behind the thread-sensitive Django ORM executor.
        mark = sync_to_async(self._mark, thread_sensitive=False)
        while True:
            try:
                await mark(pk)
            except Exception:
                # One missed beat is covered by the key's lifetime.
                logger.exception("Heartbeat failed for %s %s", self._kind, pk)
            await asyncio.sleep(self._heartbeat_seconds)
