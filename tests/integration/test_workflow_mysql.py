"""Compare competing service writes and SQL invariants on independent MySQL connections."""

import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from helpdesk.store import DomainError, Store


def database():
    url = os.environ.get("MIGRATION_MYSQL_TEST_URL")
    if not url:
        pytest.skip("MIGRATION_MYSQL_TEST_URL not set")
    parsed = make_url(url)
    if parsed.get_backend_name() != "mysql" or not (parsed.database or "").endswith(
        "_test"
    ):
        pytest.fail("Use a disposable MySQL *_test database")
    return url


def test_migration_and_parallel_ticket_claims():
    url = database()
    observer = create_engine(url)
    cfg = Config(str(Path(__file__).resolve().parents[2] / "alembic.ini"))
    with observer.begin() as c:
        cfg.attributes["connection"] = c
        command.upgrade(cfg, "head")
        command.check(cfg)
    store = Store(url)
    store.seed_demo("local-test-password")
    try:
        with observer.connect() as c:
            ids = dict(c.execute(text("SELECT username,id FROM users")).all())
        reporter = ids["alpha-user"]
        staff = [ids["alpha-agent"], ids["alpha-backup"]]
        start = Barrier(2)
        with ThreadPoolExecutor(max_workers=2) as pool:
            for _ in range(10):
                t, _ = store.create_ticket(
                    reporter, "device", "network failure", uuid4().hex
                )
                tid = t["id"]

                def claim(uid, tid=tid):
                    start.wait(timeout=10)
                    try:
                        return uid, store.update_ticket(uid, tid, "in_progress", 1)[
                            "version"
                        ]
                    except DomainError as e:
                        return uid, e.code

                outcomes = dict(pool.map(claim, staff))
                assert set(outcomes.values()) == {2, "VERSION_CONFLICT"}
                winner = next(uid for uid in staff if outcomes[uid] == 2)
                with observer.connect() as c:
                    row = c.execute(
                        text("SELECT version,assignee_id FROM tickets WHERE id=:t"),
                        {"t": tid},
                    ).one()
                    events = c.execute(
                        text(
                            "SELECT version,actor_id,kind FROM ticket_events WHERE ticket_id=:t ORDER BY version"
                        ),
                        {"t": tid},
                    ).all()
                    assert row == (2, winner)
                    assert events == [(1, reporter, "created"), (2, winner, "claimed")]
    finally:
        store.engine.dispose()
        observer.dispose()
