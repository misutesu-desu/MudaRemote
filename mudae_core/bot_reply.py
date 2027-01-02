"""Shared reply data and retry delays for command flows."""

import asyncio
from dataclasses import dataclass
from typing import Optional

BACKOFF_STEPS_SECONDS = (600.0, 1800.0, 3600.0, 10800.0, 21600.0)


@dataclass(frozen=True)
class BotReply:
    message_id: object
    channel_id: object
    text: str
    reference_id: Optional[object] = None


async def within(awaitable, timeout):
    """``asyncio.wait_for`` that never swallows a cancel.

    Before Python 3.12 a cancel that comes together with the result is lost there, and the run would buy on;
    the library also turns a cancel during a press into an error of its own.
    """
    task = asyncio.ensure_future(awaitable)
    try:
        await asyncio.wait({task}, timeout=timeout)
        in_time = task.done()
    finally:
        if not task.done():
            task.cancel()
            await asyncio.wait({task})
        if not task.cancelled():
            task.exception()  # looked at, so that nothing complains when it is not used
    if not in_time:
        raise asyncio.TimeoutError()
    return task.result()
