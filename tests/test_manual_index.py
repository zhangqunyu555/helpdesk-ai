"""Indexed results must preserve authorization, source versions and exact offsets."""

import random

import pytest
from sqlalchemy import event, text

from helpdesk.jobs import drain_local
from helpdesk.retrieval import rank_manuals
from helpdesk.store import DomainError, Store


@pytest.fixture
def catalog(tmp_path):
    store = Store(f"sqlite:///{tmp_path / 'manuals.db'}")
    store.seed_demo("a-synthetic-password")
    with store.engine.connect() as c:
        ids = dict(c.execute(text("select username,id from users")).all())
    yield store, ids
    store.engine.dispose()


def publish(store, staff, title, body, key=None):
    job = store.submit_document(staff, title, body, key)
    drain_local(store)
    assert store.get_job(staff, job["id"])["status"] == "completed"
    return job["doc_id"]


def test_authorized_only_versioned_and_read_bound(catalog):
    store, ids = catalog
    agent = ids["alpha-agent"]
    uid = ids["alpha-user"]
    names = [
        publish(
            store, agent, f"手册{i}", f"型号 A{i + 100} 错误 E{i + 9000} 更换适配器。"
        )
        for i in range(35)
    ]
    publish(store, ids["beta-agent"], "A100 E9000", "另一团队的资料 E9000。")
    statements = []
    event.listen(
        store.engine,
        "before_cursor_execute",
        lambda _c, _u, s, *_: statements.append(s),
    )
    result = store.search_manuals(uid, "E9000")
    assert [r["id"] for r in result] == names[:1]
    assert any("manual_postings" in sql for sql in statements)
    read = [sql for sql in statements if "documents.text" in sql]
    assert read and all("documents.id" in sql.partition("WHERE")[2] for sql in read)
    publish(store, agent, "改版", "E9001 新版排查。", names[0])
    assert not store.search_manuals(uid, "E9000")
    assert {r["version"] for r in store.search_manuals(uid, "E9001")} == {1, 2}
    with store.engine.begin() as c:
        c.execute(text("UPDATE users SET team_id='beta' WHERE id=:i"), {"i": uid})
    [only] = store.search_manuals(uid, "E9000")
    assert "另一团队" in only["excerpt"]
    with pytest.raises(DomainError, match="UNAUTHENTICATED"):
        store.search_manuals("unknown", "E9000")


def test_index_preserves_reference_ranking_for_window_ties_and_boundaries(catalog):
    store, ids = catalog
    staff = ids["alpha-agent"]
    rng = random.Random(756)
    symbols = [
        " A200 ",
        " E721 ",
        "中文",
        "指示灯",
        "E7210",
        "XE721",
        " USB-33 ",
        "USB",
        "XY",
        "设备硬件",
        "。",
        "🔥",
    ]
    for i in range(26):
        body = "".join(rng.choices(symbols, k=rng.randrange(20, 930)))
        publish(store, staff, "".join(rng.choices(symbols, k=4)), body)
    publish(store, staff, "末页", "。" * 49980 + "E721 硬件指示灯")
    publish(store, staff, "拆词", "。" * 1495 + "XE7210" + "。" * 2000 + "E721")
    corpus = store.list_documents(ids["alpha-user"])
    queries = [
        "E721",
        "e721",
        "E7210 USB",
        "A200 指示灯",
        "中文",
        "---",
        "设备硬件",
        "找不到的工单",
        "安全",
        "A100",
    ]
    queries += ["".join(rng.choices(symbols, k=5)) for _ in range(25)]
    for q in queries:
        assert store.search_manuals(ids["alpha-user"], q) == rank_manuals(corpus, q), q


def test_index_and_publication_commit_or_rollback_together(catalog):
    store, ids = catalog
    agent = ids["alpha-agent"]
    key = publish(store, agent, "旧版", "E012 原版可见。")
    job = store.submit_document(agent, "发布中断", "E013 新版不能泄露。", key)
    with store.engine.begin() as c:
        c.execute(
            text(
                "CREATE TRIGGER fail_terms BEFORE INSERT ON manual_postings BEGIN SELECT RAISE(ABORT,'terms unavailable'); END"
            )
        )
    from sqlalchemy.exc import SQLAlchemyError

    with pytest.raises(SQLAlchemyError):
        drain_local(store)
    assert store.get_job(agent, job["id"])["status"] == "queued"
    assert store.search_manuals(agent, "E012")[0]["version"] == 1
    assert store.search_manuals(agent, "E013") == []
    with store.engine.begin() as c:
        c.execute(text("DROP TRIGGER fail_terms"))
    drain_local(store)
    assert store.search_manuals(agent, "E013")[0]["version"] == 2
    assert not store.search_manuals(agent, "E012")
