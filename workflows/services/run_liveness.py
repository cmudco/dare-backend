"""Which workflow runs some web process is executing right now.

A run executes inside the web server, so a restart ends it without a word. While
it executes it keeps a short-lived key in the shared cache: a run that is not
over and has no key has lost its process.
"""

import asyncio
import logging
from contextlib import asynccontextmanager
from typing import AsyncIterator, Iterable, Set

from asgiref.sync import sync_to_async
from django.core.cache import cache

logger = logging.getLogger(__name__)

HEARTBEAT_SECONDS = 20
LIVE_SECONDS = 90


def _key(run_id: int) -> str:
    return f"workflow_run_live:{run_id}"


def _mark_live(run_id: int) -> None:
    cache.set(_key(run_id), True, LIVE_SECONDS)


@asynccontextmanager
async def executing(run_id: int) -> AsyncIterator[None]:
    """Mark the run live for as long as the block runs."""
    heartbeat = asyncio.create_task(_beat(run_id))
    try:
        yield
    finally:
        heartbeat.cancel()


async def _beat(run_id: int) -> None:
    # Redis I/O must not queue behind the thread-sensitive Django ORM executor.
    mark_live = sync_to_async(_mark_live, thread_sensitive=False)
    while True:
        try:
            await mark_live(run_id)
        except Exception:
            # One missed beat is covered by the key's lifetime.
            logger.exception("Heartbeat failed for workflow run %s", run_id)
        await asyncio.sleep(HEARTBEAT_SECONDS)


def live_run_ids(run_ids: Iterable[int]) -> Set[int]:
    keys = {_key(run_id): run_id for run_id in run_ids}
    return {keys[key] for key in cache.get_many(list(keys))}
