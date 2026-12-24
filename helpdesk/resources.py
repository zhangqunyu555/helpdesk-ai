"""Bounded local admission; Redis is an optional shared cache/quota service."""

import asyncio
import hashlib
import json
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from time import monotonic

from redis import Redis
from redis.backoff import NoBackoff
from redis.exceptions import RedisError
from redis.retry import Retry

from helpdesk.store import DomainError


class AdmissionGate:
    """One process, per-user fairness: an ineligible head cannot block other users."""

    def __init__(
        self, capacity=4, per_user=2, queue_size=16, wait_timeout=5.0, *, service="AI"
    ):
        self.service = service
        if min(capacity, per_user) < 1 or queue_size < 0 or wait_timeout <= 0:
            raise ValueError("Invalid admission limits")
        self.capacity, self.per_user = capacity, per_user
        self.queue_size, self.wait_timeout = queue_size, wait_timeout
        self.active = 0
        self.by_user = defaultdict(int)
        self.waiting = deque()
        self.condition = asyncio.Condition()

    def _eligible(self, uid):
        return self.active < self.capacity and self.by_user.get(uid, 0) < self.per_user

    def _next(self):
        return next((entry for entry in self.waiting if self._eligible(entry[1])), None)

    @asynccontextmanager
    async def enter(self, uid):
        started = monotonic()
        entry = (object(), uid)
        acquired = False
        async with self.condition:
            if self._eligible(uid) and self._next() is None:
                acquired = True
            else:
                if len(self.waiting) >= self.queue_size:
                    raise DomainError(429, f"{self.service}_QUEUE_FULL")
                self.waiting.append(entry)
                try:
                    async with asyncio.timeout(self.wait_timeout):
                        await self.condition.wait_for(lambda: self._next() == entry)
                    self.waiting.remove(entry)
                    acquired = True
                except TimeoutError:
                    raise DomainError(503, f"{self.service}_QUEUE_TIMEOUT") from None
                finally:
                    if not acquired:
                        self.waiting.remove(entry)
                        self.condition.notify_all()
            self.active += 1
            self.by_user[uid] += 1
        try:
            yield monotonic() - started
        finally:
            async with self.condition:
                self.active -= 1
                self.by_user[uid] -= 1
                if self.by_user[uid] == 0:
                    del self.by_user[uid]
                self.condition.notify_all()

    def snapshot(self):
        return {
            "active": self.active,
            "queued": len(self.waiting),
            "capacity": self.capacity,
            "per_user": self.per_user,
            "queue_limit": self.queue_size,
        }


_QUOTA = """
local value = redis.call('INCR', KEYS[1])
if value == 1 then redis.call('EXPIRE', KEYS[1], ARGV[1]) end
return {value, redis.call('TTL', KEYS[1])}
"""


class RedisServices:
    def __init__(
        self, url=None, *, limit=12, window=60, cache_ttl=120, namespace="helpdesk:v2"
    ):
        self.client = (
            Redis.from_url(
                url,
                decode_responses=True,
                socket_timeout=1,
                socket_connect_timeout=1,
                retry=Retry(NoBackoff(), 0),
            )
            if url
            else None
        )
        self.limit, self.window, self.cache_ttl = limit, window, cache_ttl
        self.namespace = namespace
        self.hits = self.misses = self.errors = 0

    def ready(self):
        try:
            return self.client is None or bool(self.client.ping())
        except RedisError:
            self.errors += 1
            return False

    def login_limit(self, username, peer):
        if self.client is None:
            return
        for scope, value, limit in (
            ("peer", peer, 60),
            ("account", username.strip().casefold(), 8),
        ):
            key = hashlib.sha256(value.encode()).hexdigest()
            try:
                attempts, _ = self.client.eval(
                    _QUOTA, 1, f"{self.namespace}:login:{scope}:{key}", 60
                )
            except RedisError:
                self.errors += 1
                raise DomainError(503, "LOGIN_SERVICE_UNAVAILABLE") from None
            if attempts > limit:
                raise DomainError(429, "LOGIN_THROTTLED")

    def check_quota(self, user_id):
        if self.client is None:
            return {"enabled": False, "remaining": None}
        key = f"{self.namespace}:quota:{user_id}"
        try:
            used, ttl = self.client.eval(_QUOTA, 1, key, self.window)
        except RedisError:
            self.errors += 1
            raise DomainError(503, "QUOTA_SERVICE_UNAVAILABLE") from None
        if used > self.limit:
            raise DomainError(429, "AI_QUOTA_EXCEEDED")
        return {"enabled": True, "remaining": self.limit - used, "reset_in": ttl}

    def documents(self, store, uid):
        if self.client is None:
            return store.list_documents(uid)
        # Re-authorize before every cache lookup. The revision changes on publication.
        revision = store.document_revision(uid)
        key = f"{self.namespace}:docs:{uid}:{hashlib.sha256(revision.encode()).hexdigest()}"
        try:
            raw = self.client.get(key)
            if raw is not None:
                self.hits += 1
                return json.loads(raw)
        except (RedisError, ValueError):
            self.errors += 1
        self.misses += 1
        documents = store.list_documents(uid)
        try:
            self.client.set(
                key, json.dumps(documents, ensure_ascii=False), ex=self.cache_ttl
            )
        except RedisError:
            self.errors += 1
        return documents

    def close(self):
        if self.client:
            self.client.close()


class CachedStore:
    def __init__(self, store, services):
        self.store, self.services = store, services

    def __getattr__(self, key):
        return getattr(self.store, key)

    def list_documents(self, uid):
        return self.services.documents(self.store, uid)


async def until_disconnect(request, awaitable):
    """Cancel queued or active work on disconnect; provider billing is separate."""
    work = disconnected = None
    stopped = asyncio.Event()

    async def watch():
        while not stopped.is_set():
            if await request.is_disconnected():
                return
            await asyncio.sleep(0.1)

    try:
        # Reject an already closed request before scheduling quota/model work.
        if await request.is_disconnected():
            raise DomainError(499, "CLIENT_DISCONNECTED")
        work = asyncio.create_task(awaitable)
        disconnected = asyncio.create_task(watch())
        done, _ = await asyncio.wait(
            (work, disconnected), return_when=asyncio.FIRST_COMPLETED
        )
        if work in done:
            return await work
        raise DomainError(499, "CLIENT_DISCONNECTED")
    finally:
        stopped.set()
        if work is None and asyncio.iscoroutine(awaitable):
            # A coroutine passed by the caller has not started, including when
            # cancellation happens during the initial disconnect check.
            awaitable.close()
        tasks = [task for task in (work, disconnected) if task is not None]
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
