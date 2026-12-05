"""Background task registry.

Keeps strong references so long-running tasks are not garbage collected and
lets the shutdown hook cancel everything cleanly.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Coroutine, Optional

log = logging.getLogger(__name__)

_tasks: set[asyncio.Task[Any]] = set()


def spawn(coro: Coroutine[Any, Any, Any], name: Optional[str] = None) -> asyncio.Task[Any]:
    task = asyncio.create_task(coro, name=name)
    _tasks.add(task)
    task.add_done_callback(_on_done)
    return task


def _on_done(task: asyncio.Task[Any]) -> None:
    _tasks.discard(task)
    if task.cancelled():
        return
    exc = task.exception()
    if exc is not None:
        log.error("Background task %s failed: %r", task.get_name(), exc, exc_info=exc)


def count() -> int:
    return len([task for task in _tasks if not task.done()])


async def cancel_all(timeout: float = 5.0) -> None:
    pending = [task for task in _tasks if not task.done()]
    for task in pending:
        task.cancel()
    if pending:
        await asyncio.wait(pending, timeout=timeout)
    log.info("Cancelled %d background task(s)", len(pending))
