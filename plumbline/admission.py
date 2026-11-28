"""Admission control.

A pod admits at most `max_concurrency` searches at a time. Up to `max_queue`
more may wait, each for at most `max_wait_s`. Anything beyond that is
refused at once with 429 and a Retry-After value, so the requests that are
admitted keep to the latency target.
"""

from __future__ import annotations

import asyncio
import math
from contextlib import asynccontextmanager


class Rejected(Exception):
    def __init__(self, reason: str, retry_after_s: int):
        super().__init__(reason)
        self.reason = reason
        self.retry_after_s = retry_after_s


class Admission:
    def __init__(self, max_concurrency: int, max_queue: int, max_wait_s: float):
        self.max_concurrency = max_concurrency
        self.max_queue = max_queue
        self.max_wait_s = max_wait_s
        self._sem = asyncio.Semaphore(max_concurrency)
        self.waiting = 0
        self.active = 0

    def _retry_after(self) -> int:
        # One second covers a full queue drained at the admitted rate. The
        # value grows when the queue stays full, up to five seconds.
        return max(1, min(5, math.ceil(self.waiting / max(1, self.max_concurrency))))

    @asynccontextmanager
    async def slot(self):
        if self.waiting >= self.max_queue:
            raise Rejected("queue_full", self._retry_after())
        self.waiting += 1
        try:
            await asyncio.wait_for(self._sem.acquire(), timeout=self.max_wait_s)
        except TimeoutError:
            raise Rejected("queue_timeout", self._retry_after()) from None
        finally:
            self.waiting -= 1
        self.active += 1
        try:
            yield
        finally:
            self.active -= 1
            self._sem.release()
