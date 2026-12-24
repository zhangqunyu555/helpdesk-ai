"""Fail closed after a disconnect. Only the per-process supervisor probes SQL."""

import asyncio
from threading import Lock

from helpdesk.errors import DomainError


class DatabaseGuard:
    def __init__(self, store):
        self.store = store
        self._lock = Lock()
        self._generation = 0
        self._open = False

    @property
    def open(self):
        with self._lock:
            return self._open

    def on_error(self, ctx):
        # A stale pooled connection can be transparently replaced during pre-ping.
        # A subsequent failed connection attempt will have its own error event.
        if ctx.is_pre_ping:
            return
        args = getattr(ctx.original_exception, "args", ())
        if ctx.is_disconnect or (
            args and args[0] in (2002, 2003, 2005, 2006, 2013, 2055)
        ):
            with self._lock:
                self._generation += 1
                self._open = True

    def require(self, refused):
        if self.open:
            refused.inc()
            raise DomainError(503, "STORE_UNAVAILABLE")

    def probe(self):
        with self._lock:
            if not self._open:
                return
            generation = self._generation
        # No lock during I/O. A more recent outage takes precedence over this result.
        if self.store.ready():
            with self._lock:
                if self._generation == generation:
                    self._open = False

    async def watch(self, stop: asyncio.Event, period=1.0):
        while not stop.is_set():
            try:
                await asyncio.wait_for(stop.wait(), timeout=period)
            except TimeoutError:
                if self.open:
                    await asyncio.to_thread(self.probe)
