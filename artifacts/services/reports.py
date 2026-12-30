"""The browser's word on whether a new version ran, for the tool that waits for it.

It lives in the process that runs the turn. When the browser's socket is in another one,
for example after a reconnect, nobody seems to have the chat open here (``is_watched``), and
the tool usually does not wait at all.
"""

import asyncio
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass

from artifacts.constants import MAX_REPORT_ERROR_CHARS, REPORT_TIMEOUT_SECONDS

_UNNAMED_ERROR = "It failed with an error that has no message."


@dataclass(frozen=True)
class Report:
    error: str | None  # None: it ran


_expected: set[tuple[int, asyncio.Future[Report]]] = set()


@contextmanager
def expect_report(artifact_id: int) -> Iterator[Callable[[], Awaitable[Report | None]]]:
    """Listen before the version is sent, so that a fast answer is not missed.

    Example::

        with expect_report(artifact.id) as wait_for_report:
            await turn.send(event)
            report = await wait_for_report()  # None: no answer in time
    """
    answer = asyncio.get_running_loop().create_future()

    async def wait_for_report() -> Report | None:
        await asyncio.wait([answer], timeout=REPORT_TIMEOUT_SECONDS)
        return answer.result() if answer.done() else None

    _expected.add((artifact_id, answer))
    try:
        yield wait_for_report
    finally:
        _expected.remove((artifact_id, answer))


def deliver_report(artifact_id: int, error: str | None) -> None:
    """Called on the event loop, once it is clear that the reporter owns the artifact:
    the model reads the error."""
    if error is not None:
        error = error[:MAX_REPORT_ERROR_CHARS] or _UNNAMED_ERROR
    for expected_id, answer in _expected:
        # The chat may be open twice; the first answer counts.
        if expected_id == artifact_id and not answer.done():
            answer.set_result(Report(error))
