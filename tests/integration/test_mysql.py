"""Opt-in real MySQL checks. MYSQL_TEST_URL must point to a dedicated *_test DB."""

import os
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from sqlalchemy import select
from sqlalchemy.engine import make_url

from helpdesk.jobs import drain_local
from helpdesk.store import DomainError, Store, users


@pytest.fixture
def mysql_domain():
    url = os.environ.get("MYSQL_TEST_URL")
    if not url:
        pytest.skip("MYSQL_TEST_URL not set; MySQL behavior is not verified")
    parsed = make_url(url)
    if parsed.get_backend_name() != "mysql" or not parsed.database.endswith("_test"):
        pytest.fail("MYSQL_TEST_URL must use a dedicated MySQL *_test database")
    store = Store(url)
    store.seed_demo("mysql-test-password")
    with store.engine.connect() as connection:
        ids = {
            row.username: row.id
            for row in connection.execute(select(users.c.username, users.c.id))
        }
    yield store, ids
    store.engine.dispose()


def test_mysql_independent_transactions_confirm_once(mysql_domain):
    store, ids = mysql_domain
    draft = store.create_draft(ids["alpha-user"], "MySQL 并发", "真实行锁测试")
    barrier = Barrier(6)

    def confirm(index):
        barrier.wait(timeout=15)
        return store.confirm_draft(
            ids["alpha-user"], draft["id"], 1, f"{draft['id']}-{index}"
        )

    with ThreadPoolExecutor(max_workers=6) as executor:
        results = list(executor.map(confirm, range(6)))
    assert sum(created for _, created in results) == 1
    assert len({ticket["id"] for ticket, _ in results}) == 1
    with pytest.raises(DomainError, match="TICKET_NOT_FOUND"):
        store.get_ticket(ids["beta-agent"], results[0][0]["id"])


def test_mysql_jobs_and_publication(mysql_domain):
    store, ids = mysql_domain
    job = store.submit_document(ids["alpha-agent"], "MySQL 文档", "真实事务发布")
    drain_local(store, 100)
    assert store.get_job(ids["alpha-agent"], job["id"])["status"] == "completed"
    assert any(
        doc["id"] == job["doc_id"] for doc in store.list_documents(ids["alpha-user"])
    )


def test_mysql_same_key_parallel_and_lost_response_retry(mysql_domain):
    store, ids = mysql_domain
    uid = ids["alpha-user"]
    draft = store.create_draft(uid, "同键重试", "响应丢失与并发")
    barrier = Barrier(6)
    key = f"same-{draft['id']}"

    def confirm(_):
        barrier.wait(timeout=15)
        return store.confirm_draft(uid, draft["id"], 1, key)

    with ThreadPoolExecutor(max_workers=6) as executor:
        results = list(executor.map(confirm, range(6)))
    assert sum(created for _, created in results) == 1
    assert len({ticket["id"] for ticket, _ in results}) == 1
    # The first committed response was not received by the client: retry reads
    # the business receipt and checks current authorization, without another write.
    retried, created = store.confirm_draft(uid, draft["id"], 1, key)
    assert created is False and retried["id"] == results[0][0]["id"]


def test_mysql_two_sessions_edit_same_version(mysql_domain):
    store, ids = mysql_domain
    uid = ids["alpha-user"]
    draft = store.create_draft(uid, "两个编辑窗口", "相同用户两会话")
    barrier = Barrier(2)

    def edit(index):
        barrier.wait(timeout=15)
        try:
            return store.update_draft(uid, draft["id"], f"编辑 {index}", "内容", 1)
        except DomainError as error:
            return error.code

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(edit, range(2)))
    assert sum(isinstance(result, dict) for result in results) == 1
    assert results.count("VERSION_CONFLICT") == 1
    assert store.get_draft(uid, draft["id"])["version"] == 2


def test_mysql_modify_and_confirm_compete_on_locked_state(mysql_domain):
    store, ids = mysql_domain
    uid = ids["alpha-user"]
    draft = store.create_draft(uid, "原始标题", "原始描述")
    barrier = Barrier(2)

    def compete(operation):
        barrier.wait(timeout=15)
        try:
            if operation == "edit":
                return operation, store.update_draft(
                    uid, draft["id"], "新版标题", "内容", 1
                )
            return operation, store.confirm_draft(
                uid, draft["id"], 1, f"race-{draft['id']}"
            )
        except DomainError as error:
            return operation, error.code

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = dict(executor.map(compete, ("edit", "confirm")))
    final = store.get_draft(uid, draft["id"])
    if final["status"] == "confirmed":
        assert results["edit"] == "DRAFT_ALREADY_CONFIRMED"
        ticket, created = results["confirm"]
        assert created and ticket["title"] == "原始标题"
        assert final["confirmed_version"] == 1
    else:
        assert results["confirm"] == "VERSION_CONFLICT"
        assert final["title"] == "新版标题" and final["version"] == 2
        assert final["ticket_id"] is None


def test_real_draft_page_and_scope_change(mysql_domain):
    from sqlalchemy import text

    from helpdesk.store import drafts

    store, ids = mysql_domain
    u = ids["beta-user"]
    scope = ("beta", "requester")
    d = store.create_draft(u, "初稿", "离线测试")
    with pytest.raises(DomainError, match="AI_SCOPE_CHANGED"):
        store.update_draft(
            u, d["id"], "过时", "不可写入", 1, expected_scope=("alpha", "requester")
        )
    with store.engine.connect() as c:
        assert c.scalar(select(drafts.c.version).where(drafts.c.id == d["id"])) == 1
        assert c.execute(
            text("SHOW INDEX FROM drafts WHERE Key_name='ix_drafts_owner_updated'")
        ).first()
    edited = store.update_draft(u, d["id"], "补充", "版本推进", 1, expected_scope=scope)
    item = store.page_drafts(u, limit=1)["items"][0]
    assert (
        edited["version"] == 2 and item["id"] == d["id"] and "description" not in item
    )
    assert all(
        row["id"] != d["id"] for row in store.page_drafts(ids["beta-agent"])["items"]
    )


def test_team_totals_match_after_simultaneous_writes_and_rebuild(mysql_domain):
    from uuid import uuid4

    from helpdesk.queue_counts import differences, rebuild

    store, ids = mysql_domain
    agent = ids["alpha-agent"]
    before = store.ticket_summary(agent)
    start = Barrier(8)

    def cycle(i):
        uid = ids["alpha-peer" if i % 2 else "alpha-user"]
        key = uuid4().hex
        start.wait(timeout=15)
        t, _ = store.create_ticket(uid, "掉线", "设备故障", key)
        _, again = store.create_ticket(uid, "掉线", "设备故障", key)
        assert not again
        owner = ids["alpha-agent" if i % 2 else "alpha-backup"]
        store.update_ticket(owner, t["id"], "in_progress", 1)
        if i % 2:
            store.update_ticket(owner, t["id"], "resolved", 2, "已恢复")
        return t["id"]

    with ThreadPoolExecutor(max_workers=8) as pool:
        assert len(set(pool.map(cycle, range(8)))) == 8
    after = store.ticket_summary(agent)
    assert after == before | {
        "in_progress": before["in_progress"] + 4,
        "resolved": before["resolved"] + 4,
    }
    with store.engine.begin() as c:
        assert not differences(c)
        rebuild(c)
        assert not differences(c)
    assert store.ticket_summary(agent) == after


def test_mysql_two_tabs_share_one_profile_and_consume_only_one_continuation(
    mysql_domain,
):
    from helpdesk.memory import MemoryUse, Profile

    store, ids = mysql_domain
    uid = ids["alpha-peer"]
    actor = store.get_user(uid)
    scope = actor["team_id"], actor["role"]
    snapshot = store.memory.read(actor, 1)
    revision = snapshot["profile"]["revision"]
    barrier = Barrier(6)

    def save_model(index):
        profile = Profile(
            device=f"X10{index}", days=7, consent=True, expected_revision=revision
        )
        barrier.wait(timeout=15)
        try:
            return store.memory.save(actor, 1, profile)["revision"]
        except DomainError as ex:
            assert ex.code == "MEMORY_CHANGED"
            return None

    with ThreadPoolExecutor(6) as workers:
        winners = list(filter(None, workers.map(save_model, range(6))))
    assert len(winners) == 1
    context = snapshot["context"]
    if context["value"]:
        context = store.memory.clear(actor, 1, "context", context["revision"])
    start = store.memory.prepare(
        uid, scope, 1, MemoryUse(keep_revision=context["revision"]), "坏了"
    )
    pending = store.memory.no_draft(uid, scope, 1, start, True)
    plan = store.memory.prepare(
        uid,
        scope,
        1,
        MemoryUse(resume_revision=pending, profile_revision=winners[0]),
        "三楼无法启动",
    )
    # Even an exception AFTER consumption must roll back the memory update.
    with pytest.raises(DomainError, match="AI_SOURCE_CHANGED"):
        store.create_draft(
            uid,
            "回滚",
            "保持上下文",
            expected_scope=scope,
            memory_plan=plan,
            citations=[
                {
                    "source_type": "document",
                    "source_id": "absent",
                    "quote": "missing",
                    "version": 1,
                }
            ],
        )
    assert store.memory.read(actor, 1)["context"]["revision"] == pending

    def save_draft(index):
        barrier.wait(timeout=15)
        try:
            return store.create_draft(
                uid,
                f"报修 {index}",
                plan.message,
                expected_scope=scope,
                session_version=1,
                memory_plan=plan,
            )
        except DomainError as ex:
            assert ex.code == "MEMORY_CHANGED"
            return None

    with ThreadPoolExecutor(6) as workers:
        saved = list(filter(None, workers.map(save_draft, range(6))))
    assert len(saved) == 1
    assert not store.memory.read(actor, 1)["context"]["value"]
    store.memory.clear(actor, 1, "profile", winners[0])


def test_two_late_model_writes_cannot_commit_two_drafts_mysql(mysql_domain):
    from uuid import uuid4

    from helpdesk.schema import draft_receipts

    store, ids = mysql_domain
    uid = ids["alpha-user"]
    who = store.get_user(uid)
    gate = Barrier(2)
    key = "late-" + uuid4().hex
    command = store.draft_operation(key, {"message": "三楼投影仪黑屏"})

    def save(i):
        gate.wait(timeout=20)
        try:
            return store.create_draft(
                uid,
                "投影仪",
                f"三楼投影仪黑屏，候选 {i}",
                expected_scope=(who["team_id"], who["role"]),
                operation=command,
            )["id"]
        except DomainError as exc:
            assert exc.code == "GENERATION_ALREADY_SAVED"
            return None

    with ThreadPoolExecutor(2) as pool:
        outcomes = list(pool.map(save, range(2)))
    assert outcomes.count(None) == 1
    with store.engine.connect() as db:
        receipts = (
            db.execute(
                select(draft_receipts).where(
                    draft_receipts.c.user_id == uid,
                    draft_receipts.c.key == key,
                )
            )
            .mappings()
            .all()
        )
    assert len(receipts) == 1 and receipts[0]["draft_id"] in outcomes
    assert (
        store.generation_receipt(who, None, key)["draft"]["id"]
        == receipts[0]["draft_id"]
    )
    with pytest.raises(DomainError, match="IDEMPOTENCY_KEY_REUSED"):
        store.generation_receipt(who, None, key, "different")
