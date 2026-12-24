import asyncio

import pytest

from helpdesk.resources import AdmissionGate, until_disconnect
from helpdesk.store import DomainError


def test_fairness_and_queue_limit():
    async def scenario():
        gate = AdmissionGate(capacity=2, per_user=1, queue_size=1, wait_timeout=1)
        entered = asyncio.Event()
        async with gate.enter("a"):

            async def wait_a():
                async with gate.enter("a"):
                    entered.set()

            task = asyncio.create_task(wait_a())
            await asyncio.sleep(0)
            assert not entered.is_set()
            # Another tenant uses remaining capacity even while A is waiting.
            async with gate.enter("b"):
                assert gate.active == 2
            with pytest.raises(DomainError, match="AI_QUEUE_FULL"):
                async with gate.enter("a"):
                    pass
        await task
        assert gate.snapshot()["active"] == 0 and not gate.waiting

    asyncio.run(scenario())


def test_timeout_and_cancel_release_waiter_and_slot():
    async def scenario():
        gate = AdmissionGate(capacity=1, per_user=1, wait_timeout=0.02)
        async with gate.enter("a"):
            with pytest.raises(DomainError, match="AI_QUEUE_TIMEOUT"):
                async with gate.enter("b"):
                    pass
            assert not gate.waiting

            async def waiter():
                async with gate.enter("b"):
                    pass

            task = asyncio.create_task(waiter())
            await asyncio.sleep(0)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert not gate.waiting
        assert gate.active == 0

    asyncio.run(scenario())


def test_disconnect_cancels_upstream_finally_runs():
    async def scenario():
        cleaned = asyncio.Event()
        started = asyncio.Event()

        class Request:
            async def is_disconnected(self):
                return started.is_set()

        async def generation():
            started.set()
            try:
                await asyncio.sleep(10)
            finally:
                cleaned.set()

        with pytest.raises(DomainError, match="CLIENT_DISCONNECTED"):
            await until_disconnect(Request(), generation())
        assert cleaned.is_set()

    asyncio.run(scenario())


def test_slow_model_wait_and_cancellation_leave_pool_released(tmp_path, monkeypatch):
    from helpdesk import ai_service
    from helpdesk.ai_service import DraftReply
    from helpdesk.store import Store

    monkeypatch.setenv("AI_MODE", "fake")
    store = Store(f"sqlite:///{tmp_path / 'pool.db'}")
    store.seed_demo("test-password")
    uid = store.authenticate("alpha-user", "test-password")["id"]
    draft = store.create_draft(uid, "原草稿", "尚未更新的内容")

    async def scenario():
        reached = asyncio.Event()
        cleaned = asyncio.Event()

        async def slow(*args):
            reached.set()
            try:
                await asyncio.sleep(60)
                return DraftReply(answer="unreachable")
            finally:
                cleaned.set()

        monkeypatch.setattr(ai_service, "_fake_reply", slow)
        task = asyncio.create_task(
            ai_service.generate_draft(
                store, uid, "补充设备 A100 网络故障", draft["id"], 1
            )
        )
        await asyncio.wait_for(reached.wait(), 2)
        assert store.engine.pool.checkedout() == 0
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert cleaned.is_set() and store.engine.pool.checkedout() == 0
        assert store.get_draft(uid, draft["id"])["version"] == 1

    try:
        asyncio.run(scenario())
    finally:
        store.engine.dispose()


def test_already_disconnected_request_never_starts_work():
    async def scenario():
        started = False

        class Request:
            async def is_disconnected(self):
                return True

        async def work():
            nonlocal started
            started = True

        with pytest.raises(DomainError, match="CLIENT_DISCONNECTED"):
            await until_disconnect(Request(), work())
        assert not started

    asyncio.run(scenario())


def test_document_cache_hit_queries_only_authorized_revision_metadata(tmp_path):
    from sqlalchemy import event

    from helpdesk.jobs import drain_local
    from helpdesk.resources import RedisServices
    from helpdesk.store import Store

    class Cache:
        def __init__(self):
            self.items = {}

        def get(self, key):
            return self.items.get(key)

        def set(self, key, value, ex):
            self.items[key] = value

    store = Store(f"sqlite:///{tmp_path / 'revision.db'}")
    store.seed_demo("cache-test-password")
    uid = store.authenticate("alpha-user", "cache-test-password")["id"]
    agent = store.authenticate("alpha-agent", "cache-test-password")["id"]
    beta = store.authenticate("beta-user", "cache-test-password")["id"]
    service = RedisServices()
    service.client = Cache()
    statements = []

    def capture(_connection, _cursor, statement, _parameters, _context, _many):
        statements.append(statement)

    event.listen(store.engine, "before_cursor_execute", capture)
    try:
        first = service.documents(store, uid)
        revision = store.document_revision(uid)
        statements.clear()
        assert service.documents(store, uid) == first
        assert service.hits == 1
        selects = [
            sql for sql in statements if sql.lstrip().upper().startswith("SELECT")
        ]
        assert any(
            "documents.id" in sql and "documents.version" in sql for sql in selects
        )
        assert all(
            "documents.text" not in sql and "documents.title" not in sql
            for sql in selects
        )
        assert all(doc["id"] != "beta-printer" for doc in first)
        assert store.document_revision(beta) != revision
        store.submit_document(
            agent, "A100 新手册", "公开给 Alpha 的更新正文", "alpha-network"
        )
        drain_local(store)
        assert store.document_revision(uid) != revision
        assert (
            next(
                doc
                for doc in service.documents(store, uid)
                if doc["id"] == "alpha-network"
            )["version"]
            == 2
        )
        with pytest.raises(DomainError, match="UNAUTHENTICATED"):
            store.document_revision("missing-user")
    finally:
        event.remove(store.engine, "before_cursor_execute", capture)
        store.engine.dispose()


def test_cancel_during_slot_acquisition_still_releases_the_slot():
    from threading import Event

    from helpdesk.resources import RedisServices

    class Delayed(RedisServices):
        def claim(self, *args):
            entered.set()
            assert gate.wait(2)
            return "my-grant"

        def release(self, item):
            released.append(item)

    entered, gate = Event(), Event()
    released = []
    service = Delayed()

    async def run():
        async def work():
            async with service.generation_slot("alpha", 1, 1):
                pytest.fail("Cancelled request reached generation")

        task = asyncio.create_task(work())
        try:
            assert await asyncio.to_thread(entered.wait, 1)
            task.cancel()
            await asyncio.sleep(0)
        finally:
            gate.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert released == ["my-grant"]

    asyncio.run(run())


def test_redis_disconnect_rejects_new_work_but_release_never_loses_an_existing_result():
    from redis.exceptions import ConnectionError

    from helpdesk.resources import RedisServices

    class Client:
        connected = False

        def eval(self, *args):
            if not self.connected:
                raise ConnectionError("private address")
            return 1

    service = RedisServices()
    service.client = Client()
    with pytest.raises(DomainError, match="QUOTA_SERVICE_UNAVAILABLE"):
        service.claim("user", 2, 1)
    service.client.connected = True
    lease = service.claim("user", 2, 1)
    service.client.connected = False
    service.release(lease)
    assert service.errors == 2
