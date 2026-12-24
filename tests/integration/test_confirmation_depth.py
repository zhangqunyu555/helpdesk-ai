"""Opt-in MySQL confirmation experiments, including controlled lock/HTTP timing.

CONFIRMATION_MYSQL_TEST_URL must name a dedicated *_test database. The account
needs performance_schema access to observe actual row-lock waits. Set
CONFIRMATION_EVIDENCE_DIR to retain synthetic event and independent SQL evidence.
No production hooks or external model calls are used.
"""

import asyncio
import json
import os
import platform
import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import create_engine, event, insert, select, text, update
from sqlalchemy.engine import make_url

from helpdesk.store import DomainError, Store, drafts, receipts, tickets


class Evidence:
    def __init__(self, directory):
        self.directory = Path(directory) if directory else None
        self.run_id = uuid4().hex
        self.lock = threading.Lock()
        self.events = []

    def record(self, kind, **details):
        row = {
            "run_id": self.run_id,
            "utc": datetime.now(UTC).isoformat(),
            "monotonic": time.monotonic(),
            "thread": threading.current_thread().name,
            "event": kind,
            **details,
        }
        with self.lock:
            self.events.append(row)
            if self.directory:
                self.directory.mkdir(parents=True, exist_ok=True)
                with (self.directory / "events.jsonl").open("a") as handle:
                    handle.write(
                        json.dumps(row, ensure_ascii=False, default=str) + "\n"
                    )


@pytest.fixture(scope="module")
def database():
    raw_url = os.getenv("CONFIRMATION_MYSQL_TEST_URL")
    if not raw_url:
        pytest.skip("CONFIRMATION_MYSQL_TEST_URL not set; depth experiment not run")
    url = make_url(raw_url)
    if url.get_backend_name() != "mysql" or not (url.database or "").endswith("_test"):
        pytest.fail(
            "confirmation experiments require a dedicated MySQL *_test database"
        )
    store = Store(raw_url)
    store.seed_demo("confirmation-depth-only-password")
    uid = store.authenticate("alpha-user", "confirmation-depth-only-password")["id"]
    # Independent engine and literal SQL keep the result oracle outside Store.
    observer = create_engine(raw_url, isolation_level="READ COMMITTED")
    evidence = Evidence(os.getenv("CONFIRMATION_EVIDENCE_DIR"))
    with observer.connect() as connection:
        info = dict(
            connection.execute(
                text(
                    "SELECT VERSION() AS mysql_version, @@transaction_isolation AS isolation_level, "
                    "DATABASE() AS database_name"
                )
            )
            .mappings()
            .one()
        )
    evidence.record(
        "environment",
        python=platform.python_version(),
        platform=platform.platform(),
        **info,
        scope="isolated MySQL; deterministic thread schedules; localhost HTTP",
    )
    yield store, uid, observer, evidence
    store.engine.dispose()
    observer.dispose()


@pytest.fixture
def case(database, request):
    store, uid, observer, evidence = database
    evidence.record("case_start", test=request.node.name)
    draft = store.create_draft(uid, "原始标题", "原始描述")
    yield store, uid, observer, evidence, draft
    evidence.record("case_end", test=request.node.name)


def snapshot(case, label):
    _, _, observer, evidence, draft = case
    queries = {
        "draft": "SELECT * FROM drafts WHERE id = :did",
        "tickets": "SELECT * FROM tickets WHERE source_draft_id = :did ORDER BY id",
        "receipts": "SELECT r.* FROM receipts r JOIN tickets t ON t.id = r.ticket_id "
        "WHERE t.source_draft_id = :did ORDER BY r.`key`",
    }
    with observer.connect() as connection:
        rows = {
            name: [
                dict(row)
                for row in connection.execute(
                    text(query), {"did": draft["id"]}
                ).mappings()
            ]
            for name, query in queries.items()
        }
    evidence.record(
        "sql_snapshot",
        label=label,
        sql=queries,
        parameters={"did": draft["id"]},
        rows=rows,
    )
    return rows


def assert_confirmed(rows, version, title, description, receipt_count):
    assert len(rows["tickets"]) == 1, "a draft must create exactly one ticket"
    ticket = rows["tickets"][0]
    draft = rows["draft"][0]
    assert (ticket["title"], ticket["description"]) == (title, description)
    assert (draft["status"], draft["confirmed_version"], draft["version"]) == (
        "confirmed",
        version,
        version + 1,
    )
    assert draft["ticket_id"] == ticket["id"]
    assert len(rows["receipts"]) == receipt_count
    assert all(row["ticket_id"] == ticket["id"] for row in rows["receipts"])


def wait_for_lock_waiters(case, count=1):
    """Do not confuse a scheduled thread with a transaction blocked in MySQL."""
    _, _, observer, evidence, draft = case
    query = """
        SELECT DISTINCT w.REQUESTING_ENGINE_TRANSACTION_ID AS waiting_transaction,
                        l.OBJECT_SCHEMA AS database_name, l.OBJECT_NAME AS table_name,
                        l.INDEX_NAME AS index_name, l.LOCK_DATA AS lock_data
        FROM performance_schema.data_lock_waits w
        JOIN performance_schema.data_locks l ON l.ENGINE_LOCK_ID = w.REQUESTING_ENGINE_LOCK_ID
        WHERE l.OBJECT_SCHEMA = DATABASE() AND l.OBJECT_NAME = 'drafts'
          AND l.LOCK_DATA LIKE :did
    """
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        with observer.connect() as connection:
            rows = [
                dict(row)
                for row in connection.execute(
                    text(query), {"did": f"%{draft['id']}%"}
                ).mappings()
            ]
        if len(rows) >= count:
            evidence.record("mysql_lock_wait_observed", sql=query, rows=rows)
            return
        time.sleep(0.01)
    pytest.fail(f"did not observe {count} MySQL draft row-lock waiters")


def outcome(operation):
    try:
        return operation()
    except DomainError as error:
        return error.code


@pytest.mark.parametrize("same_key", [True, False], ids=["same-key", "different-keys"])
def test_confirmers_wait_for_lock_then_create_one_ticket(case, same_key):
    store, uid, observer, evidence, draft = case
    keys = [f"{draft['id']}-{0 if same_key else i}" for i in range(4)]
    with ThreadPoolExecutor(max_workers=4) as executor:
        with observer.begin() as holder:
            holder.execute(
                text("SELECT id FROM drafts WHERE id=:did FOR UPDATE"),
                {"did": draft["id"]},
            )
            futures = [
                executor.submit(store.confirm_draft, uid, draft["id"], 1, key)
                for key in keys
            ]
            try:
                wait_for_lock_waiters(case, 4)
            finally:
                evidence.record("release_external_draft_lock", draft_id=draft["id"])
        results = [future.result(timeout=10) for future in futures]
    assert sum(created for _, created in results) == 1
    assert len({ticket["id"] for ticket, _ in results}) == 1
    assert_confirmed(
        snapshot(case, "parallel_confirmation"),
        1,
        "原始标题",
        "原始描述",
        1 if same_key else 4,
    )


@contextmanager
def pause_winner_before_draft_update(store, evidence):
    reached, release = threading.Event(), threading.Event()

    def pause(_conn, _cursor, statement, _parameters, _context, _many):
        if threading.current_thread().name.startswith(
            "winner"
        ) and statement.startswith("UPDATE drafts"):
            evidence.record("winner_has_draft_lock_before_update")
            reached.set()
            if not release.wait(10):
                raise RuntimeError("test did not release winning transaction")

    event.listen(store.engine, "before_cursor_execute", pause)
    try:
        yield reached, release
    finally:
        release.set()
        event.remove(store.engine, "before_cursor_execute", pause)


@pytest.mark.parametrize("winner", ["edit", "confirm"])
def test_edit_confirmation_competition_has_controlled_order(case, winner):
    store, uid, _, evidence, draft = case
    operations = {
        "edit": lambda: store.update_draft(
            uid, draft["id"], "修改后标题", "修改后描述", 1
        ),
        "confirm": lambda: store.confirm_draft(uid, draft["id"], 1, draft["id"]),
    }
    loser = "confirm" if winner == "edit" else "edit"
    with (
        pause_winner_before_draft_update(store, evidence) as (reached, release),
        ThreadPoolExecutor(1, thread_name_prefix="winner") as first,
        ThreadPoolExecutor(1, thread_name_prefix="loser") as second,
    ):
        winning = first.submit(outcome, operations[winner])
        try:
            assert reached.wait(5), "winner did not reach its locked update"
            losing = second.submit(outcome, operations[loser])
            wait_for_lock_waiters(case)
        finally:
            release.set()
        results = {
            winner: winning.result(timeout=10),
            loser: losing.result(timeout=10),
        }
    evidence.record("ordered_race_results", winner=winner, results=results)
    rows = snapshot(case, f"{winner}_commits_first")
    if winner == "edit":
        assert results["confirm"] == "VERSION_CONFLICT"
        assert not rows["tickets"] and not rows["receipts"]
        assert rows["draft"][0]["title"] == "修改后标题"
        assert rows["draft"][0]["version"] == 2
        confirmed, created = store.confirm_draft(uid, draft["id"], 2, draft["id"])
        assert created and confirmed["description"] == "修改后描述"
        assert_confirmed(
            snapshot(case, "confirm_updated_version"), 2, "修改后标题", "修改后描述", 1
        )
    else:
        assert results["edit"] == "DRAFT_ALREADY_CONFIRMED"
        assert_confirmed(rows, 1, "原始标题", "原始描述", 1)


def test_receipt_insert_failure_rolls_back_all_business_rows(case):
    store, uid, _, evidence, draft = case

    def fail(_conn, _cursor, statement, _parameters, _context, _many):
        if statement.startswith("INSERT INTO receipts"):
            evidence.record("injected_receipt_insert_failure", sql=statement)
            raise RuntimeError("confirmation-depth: receipt insert failure")

    event.listen(store.engine, "before_cursor_execute", fail)
    try:
        with pytest.raises(RuntimeError, match="confirmation-depth"):
            store.confirm_draft(uid, draft["id"], 1, draft["id"])
    finally:
        event.remove(store.engine, "before_cursor_execute", fail)
    rows = snapshot(case, "after_receipt_failure")
    assert rows["draft"] == [draft]
    assert not rows["tickets"] and not rows["receipts"]
    assert store.confirm_draft(uid, draft["id"], 1, draft["id"])[1] is True
    assert_confirmed(
        snapshot(case, "retry_after_rollback"), 1, "原始标题", "原始描述", 1
    )


def stale_confirmation_oracle(rows):
    assert not rows["tickets"], (
        "stale confirmation created a ticket after the edit committed"
    )
    assert not rows["receipts"]
    assert rows["draft"][0]["version"] == 2
    assert rows["draft"][0]["status"] == "editable"


@pytest.mark.parametrize(
    "broken", [False, True], ids=["production", "stale-snapshot-counterexample"]
)
def test_lock_after_read_requires_rechecking_snapshot(case, broken):
    store, uid, observer, evidence, draft = case

    def bad_confirmation():
        # Deliberately wrong, isolated demonstration: checks a snapshot before
        # taking the lock, discards the locked row, and writes without a CAS.
        stale = store.get_draft(uid, draft["id"])
        assert stale["version"] == 1
        with store._write() as session:
            session.execute(
                select(drafts).where(drafts.c.id == draft["id"]).with_for_update()
            ).one()
            user = store._user(session, uid)
            ticket = store._new_ticket(
                user, stale["title"], stale["description"], draft["id"]
            )
            session.execute(insert(tickets).values(**ticket))
            session.execute(
                update(drafts)
                .where(drafts.c.id == draft["id"])
                .values(
                    status="confirmed",
                    ticket_id=ticket["id"],
                    confirmed_version=1,
                    version=2,
                )
            )
            session.execute(
                insert(receipts).values(
                    user_id=uid,
                    key=draft["id"],
                    ticket_id=ticket["id"],
                    fingerprint="counterexample",
                )
            )
        return ticket, True

    operation = (
        bad_confirmation
        if broken
        else lambda: store.confirm_draft(uid, draft["id"], 1, draft["id"])
    )
    with ThreadPoolExecutor(1) as executor:
        with observer.begin() as holder:
            holder.execute(
                text("SELECT id FROM drafts WHERE id=:did FOR UPDATE"),
                {"did": draft["id"]},
            )
            holder.execute(
                text(
                    "UPDATE drafts SET title='修改后标题', description='修改后描述', "
                    "version=2 WHERE id=:did"
                ),
                {"did": draft["id"]},
            )
            future = executor.submit(outcome, operation)
            wait_for_lock_waiters(case)
            evidence.record("commit_edit_while_confirmation_waits", broken=broken)
        result = future.result(timeout=10)
    rows = snapshot(
        case, "stale_snapshot_counterexample" if broken else "locked_recheck"
    )
    if broken:
        with pytest.raises(
            AssertionError, match="stale confirmation created"
        ) as caught:
            stale_confirmation_oracle(rows)
        evidence.record(
            "counterexample_detected",
            assertion=str(caught.value),
            result=result,
            removed_guarantees="locked-state recheck and version-conditional write",
        )
    else:
        assert result == "VERSION_CONFLICT"
        stale_confirmation_oracle(rows)


@contextmanager
def local_http_server(application):
    import uvicorn

    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    port = listener.getsockname()[1]
    server = uvicorn.Server(
        uvicorn.Config(application, log_level="error", lifespan="on")
    )
    thread = threading.Thread(
        target=server.run, kwargs={"sockets": [listener]}, daemon=True
    )
    thread.start()
    try:
        deadline = time.monotonic() + 10
        while not server.started and thread.is_alive() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert server.started, "isolated HTTP server did not start"
        yield port
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        listener.close()
        assert not thread.is_alive(), "isolated HTTP server did not stop"


def test_committed_confirmation_survives_actual_http_response_loss(case, monkeypatch):
    store, _uid, _, evidence, draft = case
    # Importing main normally loads .env; this experiment must never read it.
    monkeypatch.setenv("PYTHON_DOTENV_DISABLED", "1")
    monkeypatch.setenv("AI_MODE", "fake")
    monkeypatch.setenv("SEED_DEMO", "0")
    from main import create_app

    application = create_app(
        store.engine.url.render_as_string(hide_password=False),
        jwt_secret="confirmation-depth-isolated-secret-00000001",
    )
    ready, release = threading.Event(), threading.Event()
    intercept = True
    path = f"/drafts/{draft['id']}/confirm"

    async def gated_application(scope, receive, send):
        async def gate(message):
            nonlocal intercept
            if (
                scope["type"] == "http"
                and scope["path"] == path
                and intercept
                and message["type"] == "http.response.start"
            ):
                intercept = False
                evidence.record(
                    "http_response_held_after_commit",
                    status=message["status"],
                    response_bytes_forwarded=0,
                )
                ready.set()
                if not await asyncio.to_thread(release.wait, 10):
                    raise RuntimeError("test did not release HTTP response")
            await send(message)

        await application(scope, receive, gate)

    try:
        with (
            local_http_server(gated_application) as port,
            httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=10) as client,
        ):
            login = client.post(
                "/auth/login",
                json={
                    "username": "alpha-user",
                    "password": "confirmation-depth-only-password",
                },
            )
            assert login.status_code == 200
            token = login.json()["access_token"]
            body = b'{"expected_version":1}'
            headers = {
                "Authorization": f"Bearer {token}",
                "Idempotency-Key": draft["id"],
            }
            wire = (
                f"POST {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n"
                f"Authorization: Bearer {token}\r\nIdempotency-Key: {draft['id']}\r\n"
                f"Content-Type: application/json\r\nContent-Length: {len(body)}\r\n\r\n"
            ).encode() + body
            connection = socket.create_connection(("127.0.0.1", port), timeout=5)
            try:
                connection.sendall(wire)
                assert ready.wait(5), "confirmation did not reach the response gate"
                before_retry = snapshot(case, "committed_before_client_disconnect")
                assert_confirmed(before_retry, 1, "原始标题", "原始描述", 1)
                connection.settimeout(0.05)
                with pytest.raises(TimeoutError):
                    connection.recv(1)
                connection.shutdown(socket.SHUT_RDWR)
                evidence.record(
                    "client_tcp_closed_before_response", received_response_bytes=0
                )
            finally:
                connection.close()
                release.set()
            retried = client.post(path, headers=headers, json={"expected_version": 1})
            assert retried.status_code == 200
            assert retried.json()["id"] == before_retry["tickets"][0]["id"]
            after_retry = snapshot(case, "http_retry_replayed_receipt")
            assert after_retry == before_retry
            evidence.record(
                "http_retry_result",
                status=retried.status_code,
                ticket_id=retried.json()["id"],
            )
    finally:
        release.set()
        application.state.store.engine.dispose()
