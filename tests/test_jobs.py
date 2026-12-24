"""Transaction boundaries, outbox recovery and permission-preserving publication."""

from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import event, func, select, update

from helpdesk.jobs import drain_local, pending_events, process_event, publish_pending
from helpdesk.store import (
    DomainError,
    Store,
    document_heads,
    documents,
    jobs,
    outbox,
    users,
)


@pytest.fixture
def domain(tmp_path):
    store = Store(f"sqlite:///{tmp_path / 'jobs.db'}")
    store.seed_demo("test-password")
    with store.engine.connect() as connection:
        ids = {
            row.username: row.id
            for row in connection.execute(select(users.c.username, users.c.id))
        }
    yield store, ids
    store.engine.dispose()


def test_import_role_and_team_scope(domain):
    store, ids = domain
    with pytest.raises(DomainError, match="AGENT_REQUIRED"):
        store.submit_document(ids["alpha-user"], "手册", "正文")
    for document_id in ("public-safety", "beta-printer", "missing"):
        with pytest.raises(DomainError, match="DOCUMENT_NOT_FOUND"):
            store.submit_document(ids["alpha-agent"], "篡改", "正文", document_id)
    job = store.submit_document(ids["alpha-agent"], "新手册", "新正文")
    with pytest.raises(DomainError, match="JOB_NOT_FOUND"):
        store.get_job(ids["beta-agent"], job["id"])
    assert store.list_jobs(ids["beta-agent"]) == []
    before = store.document_revision(ids["alpha-user"])
    assert drain_local(store)["completed"] == 1
    assert before != store.document_revision(ids["alpha-user"])
    assert any(
        doc["id"] == job["doc_id"] for doc in store.list_documents(ids["alpha-user"])
    )
    assert all(
        doc["id"] != job["doc_id"] for doc in store.list_documents(ids["beta-user"])
    )


def test_submit_and_outbox_commit_together(domain):
    store, ids = domain

    def fail(conn, cursor, statement, parameters, context, executemany):
        if statement.startswith("INSERT INTO outbox"):
            raise RuntimeError("injected outbox error")

    event.listen(store.engine, "before_cursor_execute", fail)
    try:
        with pytest.raises(RuntimeError):
            store.submit_document(ids["alpha-agent"], "原子提交", "正文")
    finally:
        event.remove(store.engine, "before_cursor_execute", fail)
    with store.engine.connect() as connection:
        assert connection.scalar(select(func.count()).select_from(jobs)) == 0
        assert connection.scalar(select(func.count()).select_from(document_heads)) == 0


def test_broker_failure_leaves_event_pending_and_duplicate_is_safe(domain):
    store, ids = domain
    job = store.submit_document(ids["alpha-agent"], "导入", "正文")

    def unavailable(event):
        raise ConnectionError("broker unavailable")

    with pytest.raises(ConnectionError):
        publish_pending(store, unavailable)
    [event] = pending_events(store)
    assert publish_pending(store, lambda event: None) == 1
    assert pending_events(store) == []
    # Publisher crash after confirming but before SQL mark may send twice.
    assert process_event(store, event) == "completed"
    assert process_event(store, event) == "completed"
    assert store.get_job(ids["alpha-agent"], job["id"])["attempts"] == 1
    assert len(store.list_document_versions(ids["alpha-agent"], job["doc_id"])) == 1


def test_old_job_cannot_overwrite_newer_submission(domain):
    store, ids = domain
    first = store.submit_document(ids["alpha-agent"], "v2", "旧内容", "alpha-network")
    second = store.submit_document(ids["alpha-agent"], "v3", "新内容", "alpha-network")
    assert (first["doc_version"], second["doc_version"]) == (2, 3)
    assert process_event(store, {"id": second["id"], "generation": 1}) == "completed"
    assert process_event(store, {"id": first["id"], "generation": 1}) == "superseded"
    current = next(
        doc
        for doc in store.list_documents(ids["alpha-user"])
        if doc["id"] == "alpha-network"
    )
    assert current["version"] == 3 and current["text"] == "新内容"


def test_finite_retry_and_fast_consumer_publish_race(domain):
    store, ids = domain
    job = store.submit_document(ids["alpha-agent"], "失败任务", "正文")

    def broken(title, text):
        raise RuntimeError("do not leak private provider exception")

    def fast_consumer(event):
        assert process_event(store, event, broken) == "queued"

    assert publish_pending(store, fast_consumer) == 1
    with store.engine.connect() as connection:
        row = connection.execute(select(outbox)).mappings().one()
        # Finishing generation 1's publisher must not swallow generation 2.
        assert row["generation"] == 2 and row["published_at"] is None
    assert process_event(store, {"id": job["id"], "generation": 1}, broken) == "queued"
    assert store.get_job(ids["alpha-agent"], job["id"])["attempts"] == 1
    assert process_event(store, {"id": job["id"], "generation": 2}, broken) == "queued"
    assert process_event(store, {"id": job["id"], "generation": 3}, broken) == "failed"
    status = store.get_job(ids["alpha-agent"], job["id"])
    assert (
        status["attempts"] == 3 and status["error_code"] == "DOCUMENT_PROCESSING_FAILED"
    )
    assert process_event(store, {"id": job["id"], "generation": 3}) == "failed"


def test_concurrent_same_delivery_publishes_one_version(domain):
    store, ids = domain
    job = store.submit_document(ids["alpha-agent"], "并发", "正文")
    with ThreadPoolExecutor(max_workers=5) as executor:
        states = list(
            executor.map(
                lambda _: process_event(store, {"id": job["id"], "generation": 1}),
                range(5),
            )
        )
    assert states == ["completed"] * 5
    assert store.get_job(ids["alpha-agent"], job["id"])["attempts"] == 1
    with store.engine.connect() as connection:
        assert (
            connection.scalar(
                select(func.count())
                .select_from(documents)
                .where(documents.c.id == job["doc_id"])
            )
            == 1
        )


def test_ticket_cursor_scope_status_and_tied_timestamps(domain):
    store, ids = domain
    tickets = [
        store.create_ticket(ids["alpha-user"], f"故障{i}", "正文", str(i))[0]
        for i in range(5)
    ]
    from helpdesk.store import tickets as ticket_table

    with store.engine.begin() as connection:
        connection.execute(
            update(ticket_table).values(created_at="2026-01-01T00:00:00+00:00")
        )
    seen, cursor = [], None
    while True:
        page = store.page_tickets(ids["alpha-user"], limit=2, cursor=cursor)
        seen.extend(ticket["id"] for ticket in page["items"])
        cursor = page["next_cursor"]
        if not cursor:
            break
    assert len(seen) == len(set(seen)) == 5
    assert store.page_tickets(ids["alpha-peer"])["items"] == []
    assert store.page_tickets(ids["beta-agent"])["items"] == []
    store.update_ticket(ids["alpha-agent"], tickets[0]["id"], "in_progress", 1)
    assert (
        len(store.page_tickets(ids["alpha-agent"], status="in_progress")["items"]) == 1
    )
    with pytest.raises(DomainError, match="INVALID_CURSOR"):
        store.page_tickets(ids["alpha-user"], cursor="broken")


def test_consumer_does_not_ack_before_database_success(domain, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock

    from helpdesk.jobs import RabbitBroker

    store, _ = domain
    broker = RabbitBroker.__new__(RabbitBroker)
    broker.queue = "test.queue"
    broker.channel = Mock()
    broker.channel.basic_get.return_value = (
        SimpleNamespace(delivery_tag=7),
        None,
        b'{"id":"abc","generation":1}',
    )
    monkeypatch.setattr(
        "helpdesk.jobs.process_event",
        Mock(side_effect=ConnectionError("db unavailable")),
    )
    with pytest.raises(ConnectionError):
        broker.consume_one(store)
    broker.channel.basic_ack.assert_not_called()
    broker.channel.basic_nack.assert_called_once_with(7, requeue=True)


def test_worker_reconnects_after_transport_failure(domain, monkeypatch, capsys):
    from unittest.mock import Mock

    from pika.exceptions import AMQPConnectionError

    from helpdesk import worker

    store, _ = domain
    broker = Mock()
    factory = Mock(side_effect=[AMQPConnectionError(), broker])
    monkeypatch.setattr(worker, "Store", lambda url, *, initialize: store)
    monkeypatch.setattr(worker, "RabbitBroker", factory)
    monkeypatch.setattr(
        worker, "run_cycle", Mock(side_effect=[{"consumed": 1}, KeyboardInterrupt()])
    )
    sleep = Mock()
    monkeypatch.setattr(worker.time, "sleep", sleep)
    monkeypatch.setattr("sys.argv", ["worker", "--mode", "both"])
    monkeypatch.setenv("RABBITMQ_URL", "amqp://test-only")
    with pytest.raises(KeyboardInterrupt):
        worker.main()
    assert factory.call_count == 2
    sleep.assert_called_once_with(2)
    broker.close.assert_called_once()
    assert "DEPENDENCY_UNAVAILABLE" in capsys.readouterr().out
