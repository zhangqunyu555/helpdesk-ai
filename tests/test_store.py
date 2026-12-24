"""Domain acceptance checks on SQLite; MySQL locking needs its own live run."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from sqlalchemy import event, func, insert, select, update

from helpdesk.store import (
    DomainError,
    Store,
    documents,
    drafts,
    receipts,
    tickets,
    users,
)


@pytest.fixture
def domain(tmp_path):
    store = Store(f"sqlite:///{tmp_path / 'test.db'}")
    store.seed_demo("test-password")
    with store.engine.connect() as connection:
        identities = {
            row.username: row.id
            for row in connection.execute(select(users.c.username, users.c.id))
        }
    yield store, identities
    store.engine.dispose()


def assert_error(code, operation, status=409):
    with pytest.raises(DomainError) as caught:
        operation()
    assert caught.value.code == code
    assert caught.value.status_code == status


def test_login_and_seed_preserve_existing_password(domain):
    store, identities = domain
    store.seed_demo("different-password")
    user = store.authenticate("alpha-user", "test-password")
    assert user == {
        "id": identities["alpha-user"],
        "username": "alpha-user",
        "team_id": "alpha",
        "role": "requester",
    }
    assert store.authenticate("alpha-user", "different-password") is None
    assert store.authenticate("missing", "test-password") is None
    assert store.get_user("missing") is None


def test_ticket_retry_parameter_mismatch_and_scopes(domain):
    store, ids = domain
    uid = ids["alpha-user"]
    ticket, created = store.create_ticket(uid, "设备无法联网", "错误码 A1", "create-1")
    assert created
    assert ticket["created_at"].endswith("+00:00")
    assert store.create_ticket(uid, "设备无法联网", "错误码 A1", "create-1") == (
        ticket,
        False,
    )
    assert_error(
        "IDEMPOTENCY_KEY_REUSED",
        lambda: store.create_ticket(uid, "更换标题", "错误码 A1", "create-1"),
    )
    assert store.list_tickets(ids["alpha-agent"]) == [ticket]
    assert store.list_tickets(ids["alpha-peer"]) == []
    assert store.list_tickets(ids["beta-agent"]) == []
    for forbidden in ("alpha-peer", "beta-user", "beta-agent"):
        assert_error(
            "TICKET_NOT_FOUND",
            lambda forbidden=forbidden: store.get_ticket(ids[forbidden], ticket["id"]),
            404,
        )
    assert_error(
        "INVALID_IDEMPOTENCY_KEY",
        lambda: store.create_ticket(uid, "有效标题", "故障描述", " "),
        422,
    )
    assert_error(
        "INVALID_CONTENT", lambda: store.create_ticket(uid, " ", "故障描述", "x"), 422
    )


def test_ticket_transitions_require_agent_and_version(domain):
    store, ids = domain
    ticket, _ = store.create_ticket(ids["alpha-user"], "设备故障", "故障描述", "ticket")
    tid, agent = ticket["id"], ids["alpha-agent"]
    assert_error(
        "AGENT_REQUIRED",
        lambda: store.update_ticket(ids["alpha-user"], tid, "in_progress", 1),
        403,
    )
    assert_error(
        "TICKET_NOT_FOUND",
        lambda: store.update_ticket(ids["beta-agent"], tid, "in_progress", 1),
        404,
    )
    assert_error(
        "INVALID_STATUS_TRANSITION",
        lambda: store.update_ticket(agent, tid, "resolved", 1),
    )
    active = store.update_ticket(agent, tid, "in_progress", 1)
    assert active["version"] == 2
    assert_error(
        "VERSION_CONFLICT", lambda: store.update_ticket(agent, tid, "resolved", 1)
    )
    assert store.update_ticket(agent, tid, "in_progress", 2) == active
    resolved = store.update_ticket(agent, tid, "resolved", 2, "复测恢复")
    assert resolved["version"] == 3
    assert_error(
        "INVALID_STATUS_TRANSITION", lambda: store.update_ticket(agent, tid, "open", 3)
    )


def test_draft_versions_confirm_and_owner_scope(domain):
    store, ids = domain
    uid = ids["alpha-user"]
    draft = store.create_draft(uid, "旧标题", "旧描述")
    did = draft["id"]
    for forbidden in ("alpha-peer", "alpha-agent", "beta-user"):
        assert_error(
            "DRAFT_NOT_FOUND",
            lambda forbidden=forbidden: store.get_draft(ids[forbidden], did),
            404,
        )
        assert_error(
            "DRAFT_NOT_FOUND",
            lambda forbidden=forbidden: store.confirm_draft(
                ids[forbidden], did, 1, "forbidden"
            ),
            404,
        )
    edited = store.update_draft(uid, did, "新标题", "新描述", 1)
    assert edited["version"] == 2
    assert_error(
        "VERSION_CONFLICT", lambda: store.update_draft(uid, did, "过期", "故障描述", 1)
    )
    assert_error("VERSION_CONFLICT", lambda: store.confirm_draft(uid, did, 1, "stale"))
    ticket, created = store.confirm_draft(uid, did, 2, "confirm")
    assert created and ticket["title"] == "新标题"
    assert store.confirm_draft(uid, did, 2, "confirm") == (ticket, False)
    assert store.confirm_draft(uid, did, 2, "new-key") == (ticket, False)
    assert_error("VERSION_CONFLICT", lambda: store.confirm_draft(uid, did, 1, "old"))
    assert_error(
        "IDEMPOTENCY_KEY_REUSED", lambda: store.confirm_draft(uid, did, 3, "confirm")
    )
    assert_error(
        "DRAFT_ALREADY_CONFIRMED",
        lambda: store.update_draft(uid, did, "迟到模型结果", "故障描述", 2),
    )
    final = store.get_draft(uid, did)
    assert final["status"] == "confirmed"
    assert final["ticket_id"] == ticket["id"]
    assert final["confirmed_version"] == 2 and final["version"] == 3


def test_concurrent_confirm_with_different_keys_creates_one_ticket(domain):
    store, ids = domain
    uid = ids["alpha-user"]
    draft = store.create_draft(uid, "并发确认", "使用不同请求键")
    workers, barrier = 6, Barrier(6)

    def confirm(index):
        # Independent engines prove this does not rely on an in-process store lock.
        independent = Store(str(store.engine.url))
        try:
            barrier.wait(timeout=10)
            return independent.confirm_draft(uid, draft["id"], 1, f"confirm-{index}")
        finally:
            independent.engine.dispose()

    with ThreadPoolExecutor(max_workers=workers) as executor:
        results = list(executor.map(confirm, range(workers)))
    assert len({ticket["id"] for ticket, _ in results}) == 1
    assert sum(created for _, created in results) == 1
    assert len(store.list_tickets(uid)) == 1
    with store.engine.connect() as connection:
        assert connection.scalar(select(func.count()).select_from(receipts)) == workers


def test_concurrent_identical_creation_is_idempotent(domain):
    store, ids = domain
    uid, barrier = ids["alpha-user"], Barrier(6)

    def create(_):
        barrier.wait(timeout=10)
        return store.create_ticket(uid, "重复提交", "故障描述", "same-key")

    with ThreadPoolExecutor(max_workers=6) as executor:
        results = list(executor.map(create, range(6)))
    assert sum(created for _, created in results) == 1
    assert len({ticket["id"] for ticket, _ in results}) == 1
    assert len(store.list_tickets(uid)) == 1


def test_concurrent_draft_updates_reject_late_generation(domain):
    store, ids = domain
    uid, barrier = ids["alpha-user"], Barrier(2)
    draft = store.create_draft(uid, "开始生成", "原描述")

    def generate(index):
        barrier.wait(timeout=10)
        try:
            return store.update_draft(uid, draft["id"], f"结果{index}", "故障描述", 1)
        except DomainError as error:
            return error.code

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(generate, range(2)))
    assert sum(isinstance(result, dict) for result in results) == 1
    assert results.count("VERSION_CONFLICT") == 1
    assert store.get_draft(uid, draft["id"])["version"] == 2


def test_failed_receipt_insert_rolls_back_ticket_and_draft(domain):
    store, ids = domain
    uid = ids["alpha-user"]
    draft = store.create_draft(uid, "事务回滚", "故障描述")

    def fail_receipt(conn, cursor, statement, parameters, context, executemany):
        if statement.startswith("INSERT INTO receipts"):
            raise RuntimeError("injected receipt failure")

    event.listen(store.engine, "before_cursor_execute", fail_receipt)
    try:
        with pytest.raises(RuntimeError, match="injected receipt failure"):
            store.confirm_draft(uid, draft["id"], 1, "will-retry")
    finally:
        event.remove(store.engine, "before_cursor_execute", fail_receipt)
    assert store.list_tickets(uid) == []
    assert store.get_draft(uid, draft["id"]) == draft
    ticket, created = store.confirm_draft(uid, draft["id"], 1, "will-retry")
    assert created and ticket["source_draft_id"] == draft["id"]


def test_receipt_replay_rechecks_current_authorization(domain):
    store, ids = domain
    uid = ids["alpha-user"]
    draft = store.create_draft(uid, "原团队资料", "故障描述")
    store.confirm_draft(uid, draft["id"], 1, "confirmed")
    with store.engine.begin() as connection:
        connection.execute(
            update(users).where(users.c.id == uid).values(team_id="beta")
        )
    assert_error(
        "TICKET_NOT_FOUND",
        lambda: store.confirm_draft(uid, draft["id"], 1, "confirmed"),
        404,
    )


def test_document_permissions_and_current_version(domain):
    store, ids = domain
    alpha = store.list_documents(ids["alpha-user"])
    beta = store.list_documents(ids["beta-user"])
    assert {doc["id"] for doc in alpha} == {"public-safety", "alpha-network"}
    assert {doc["id"] for doc in beta} == {"public-safety", "beta-printer"}
    with store.engine.begin() as connection:
        connection.execute(
            update(documents)
            .where(documents.c.id == "alpha-network")
            .values(is_current=False)
        )
        connection.execute(
            insert(documents).values(
                id="alpha-network",
                version=2,
                title="新手册",
                text="新正文",
                team_id="alpha",
                is_current=True,
            )
        )
    alpha = store.list_documents(ids["alpha-agent"])
    assert next(doc for doc in alpha if doc["id"] == "alpha-network")["version"] == 2
    assert all(set(doc) == {"id", "title", "text", "version"} for doc in alpha)


def test_persisted_state_and_unique_source_draft(domain):
    store, ids = domain
    uid = ids["alpha-user"]
    draft = store.create_draft(uid, "持久化", "故障描述")
    ticket, _ = store.confirm_draft(uid, draft["id"], 1, "saved")
    reopened = Store(str(store.engine.url))
    try:
        assert reopened.get_ticket(uid, ticket["id"]) == ticket
        assert reopened.confirm_draft(uid, draft["id"], 1, "saved") == (ticket, False)
        with reopened.engine.connect() as connection:
            assert connection.scalar(select(func.count()).select_from(tickets)) == 1
            assert connection.scalar(select(func.count()).select_from(drafts)) == 1
    finally:
        reopened.engine.dispose()
