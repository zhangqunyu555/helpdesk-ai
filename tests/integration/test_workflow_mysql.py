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


def test_utf8mb4_maximum_document_and_replacement_before_confirm():
    from helpdesk.jobs import drain_local

    db = database()
    cfg = Config(str(Path(__file__).resolve().parents[2] / "alembic.ini"))
    observer = create_engine(db)
    with observer.begin() as c:
        cfg.attributes["connection"] = c
        command.upgrade(cfg, "head")
    store = Store(db)
    store.seed_demo("local-test-password")
    try:
        with observer.connect() as c:
            ids = dict(c.execute(text("SELECT username,id FROM users")).all())
        reporter = ids["alpha-user"]
        staff = ids["alpha-agent"]
        body = "故障记录" + "🧰" * 49996
        job = store.submit_document(staff, "长文档", body)
        drain_local(store)
        assert store.get_job(staff, job["id"])["status"] == "completed"
        doc = next(
            d for d in store.list_documents(reporter) if d["id"] == job["doc_id"]
        )
        assert doc["text"] == body
        citation = {
            "source_type": "document",
            "source_id": doc["id"],
            "version": doc["version"],
            "quote": "故障记录",
        }
        draft = store.create_draft(reporter, "工位", "A100", citations=[citation])
        store.submit_document(staff, "长文档", "说明已更新", doc["id"])
        drain_local(store)
        with pytest.raises(DomainError, match="AI_SOURCE_CHANGED"):
            store.confirm_draft(reporter, draft["id"], 1, uuid4().hex)
        with observer.connect() as c:
            assert (
                c.scalar(
                    text("SELECT COUNT(*) FROM tickets WHERE source_draft_id=:d"),
                    {"d": draft["id"]},
                )
                == 0
            )
    finally:
        store.engine.dispose()
        observer.dispose()


def test_mysql_search_index_survives_offline_rebuild_and_respects_versions():
    from helpdesk import manual_index
    from helpdesk.jobs import drain_local
    from helpdesk.retrieval import rank_manuals

    url = database()
    inspector = create_engine(url)
    cfg = Config(str(Path(__file__).resolve().parents[2] / "alembic.ini"))
    with inspector.begin() as c:
        cfg.attributes["connection"] = c
        command.upgrade(cfg, "head")
        command.upgrade(cfg, "head")
        command.check(cfg)
    store = Store(url)
    try:
        store.seed_demo("local-test-password")
        with inspector.connect() as c:
            ids = dict(c.execute(text("SELECT username,id FROM users")).all())
        author, owner = ids["alpha-agent"], ids["alpha-user"]
        code = "E9248"
        job = store.submit_document(
            author, "E92480", "不可截为另一个编号。" + "。" * 49600 + code + " 保留原文"
        )
        drain_local(store)
        assert store.search_manuals(owner, code) == rank_manuals(
            store.list_documents(owner), code
        )
        assert store.search_manuals(owner, code)[0]["excerpt_start"] > 40000
        with inspector.begin() as c:
            manual_index.rebuild(c)
        assert store.search_manuals(ids["beta-user"], code) == []
        assert store.search_manuals(owner, code)[0]["version"] == 1
        store.submit_document(author, "改版", "编号已经停用", job["doc_id"])
        drain_local(store)
        assert not store.search_manuals(owner, code)
    finally:
        store.engine.dispose()
        inspector.dispose()
