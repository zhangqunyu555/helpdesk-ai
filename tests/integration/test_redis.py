import os
from uuid import uuid4

import pytest

from helpdesk.jobs import drain_local
from helpdesk.resources import RedisServices
from helpdesk.store import DomainError, Store


def test_real_redis_quota_cache_versions_and_team_isolation(tmp_path):
    url = os.getenv("REDIS_TEST_URL")
    if not url:
        pytest.skip("REDIS_TEST_URL not set; Redis behavior is not verified")
    service = RedisServices(url, limit=2, namespace="helpdesk:test:" + uuid4().hex)
    store = Store(f"sqlite:///{tmp_path / 'redis.db'}")
    store.seed_demo("test-password")
    user = store.authenticate("alpha-user", "test-password")["id"]
    agent = store.authenticate("alpha-agent", "test-password")["id"]
    beta = store.authenticate("beta-user", "test-password")["id"]
    try:
        assert service.check_quota(user)["remaining"] == 1
        assert service.check_quota(user)["remaining"] == 0
        with pytest.raises(DomainError, match="AI_QUOTA_EXCEEDED"):
            service.check_quota(user)
        assert service.check_quota(beta)["remaining"] == 1
        assert service.documents(store, user) == service.documents(store, user)
        assert service.hits == 1
        imported = store.submit_document(agent, "新版手册", "当前版本有效文本")
        drain_local(store)
        assert imported["doc_id"] in {
            doc["id"] for doc in service.documents(store, user)
        }
        assert imported["doc_id"] not in {
            doc["id"] for doc in service.documents(store, beta)
        }
        second = store.submit_document(
            agent, "新版手册", "替代旧版的内容", imported["doc_id"]
        )
        drain_local(store)
        docs = [
            doc
            for doc in service.documents(store, user)
            if doc["id"] == imported["doc_id"]
        ]
        assert len(docs) == 1 and docs[0]["version"] == second["doc_version"]
        assert docs[0]["text"] == "替代旧版的内容"
    finally:
        keys = list(service.client.scan_iter(match=service.namespace + ":*"))
        if keys:
            service.client.delete(*keys)
        service.close()
        store.engine.dispose()


def test_redis_outage_cache_falls_back_but_quota_fails_closed(tmp_path):
    store = Store(f"sqlite:///{tmp_path / 'outage.db'}")
    store.seed_demo("test-password")
    uid = store.authenticate("alpha-user", "test-password")["id"]
    service = RedisServices("redis://127.0.0.1:1/0")
    try:
        assert service.documents(store, uid) == store.list_documents(uid)
        with pytest.raises(DomainError, match="QUOTA_SERVICE_UNAVAILABLE"):
            service.check_quota(uid)
    finally:
        service.close()
        store.engine.dispose()


def test_login_limits_are_shared_and_do_not_store_cleartext_identifiers():
    url = os.getenv("REDIS_TEST_URL")
    if not url:
        pytest.skip("REDIS_TEST_URL not set")
    namespace = "desk-login-" + uuid4().hex
    first = RedisServices(url, namespace=namespace)
    second = RedisServices(url, namespace=namespace)
    try:
        assert first.ready()
        for _ in range(8):
            first.login_limit("Sam", "192.0.2.2")
        with pytest.raises(DomainError, match="LOGIN_THROTTLED"):
            second.login_limit(" sam ", "192.0.2.13")
        second.login_limit("alice", "192.0.2.13")
        keys = list(first.client.scan_iter(namespace + ":*"))
        assert keys and not any("sam" in key or "192.0" in key for key in keys)
        assert all(0 < first.client.ttl(key) <= 60 for key in keys)
    finally:
        keys = list(first.client.scan_iter(namespace + ":*"))
        if keys:
            first.client.delete(*keys)
        first.close()
        second.close()
