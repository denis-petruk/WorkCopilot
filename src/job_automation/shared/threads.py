"""Blocking work next to an event loop."""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Callable
from concurrent.futures import Future
from contextvars import copy_context
from typing import TypeVar

T = TypeVar("T")


async def in_thread(work: Callable[[], T]) -> T:
    """Run ``work`` on its own thread and wait for it.

    Cancelling stops the wait at once. The thread is a daemon, so a slow request can hold up neither Stop nor the
    end of the program, which the threads of ``asyncio.to_thread`` do.
    """
    result: Future[T] = Future()
    result.set_running_or_notify_cancel()

    def run() -> None:
        try:
            result.set_result(work())
        except BaseException as exc:  # handed to whoever waits
            result.set_exception(exc)

    threading.Thread(target=copy_context().run, args=(run,), daemon=True).start()
    return await asyncio.wrap_future(result)
