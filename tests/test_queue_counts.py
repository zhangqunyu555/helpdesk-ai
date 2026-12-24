"""Independent SQL checks for the queue totals used on every operator page."""

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from sqlalchemy import event, text

from helpdesk.store import DomainError, Store


@pytest.fixture
def desk(tmp_path):
    s = Store(f"sqlite:///{tmp_path / 'counts.db'}")
    s.seed_demo("sample-team-password")
    with s.engine.connect() as c:
        ids = dict(c.execute(text("SELECT username,id FROM users")).all())
    yield s, ids
    s.engine.dispose()


def verify(s, ids):
    with s.engine.connect() as c:
        by_status = c.execute(
            text("SELECT team_id,status,COUNT(*) FROM tickets GROUP BY team_id,status")
        ).all()
        projection = c.execute(
            text(
                "SELECT team_id,status,SUM(total) FROM ticket_counts WHERE total>0 GROUP BY team_id,status"
            )
        ).all()
        assert sorted(projection) == sorted(by_status)
        for name, uid in ids.items():
            rows = c.execute(
                text(
                    "SELECT t.status,t.assignee_id FROM tickets t JOIN users u ON u.team_id=t.team_id "
                    "WHERE u.id=:id AND (u.role='agent' OR t.requester_id=:id)"
                ),
                {"id": uid},
            ).all()
            counts = Counter(row[0] for row in rows)
            expected = {col: counts[col] for col in ["open", "in_progress", "resolved"]}
            expected["mine"] = sum(
                row[0] == "in_progress" and row[1] == uid for row in rows
            )
            assert s.ticket_summary(uid) == expected, name


def test_totals_stay_exact_through_retries_transfers_and_reopens(desk):
    s, ids = desk
    reporter, a, b = ids["alpha-user"], ids["alpha-agent"], ids["alpha-backup"]
    for i in range(5):
        s.create_ticket(reporter, "未解决", "继续排查", str(i))
    s.create_ticket(ids["alpha-peer"], "同队", "另一账号", "dup")
    s.create_ticket(ids["beta-user"], "另一团队", "不应计入", "dup")
    d = s.create_draft(reporter, "标题", "描述")
    t, created = s.confirm_draft(reporter, d["id"], 1, "confirm")
    assert created
    assert s.confirm_draft(reporter, d["id"], 1, "confirm") == (t, False)
    verify(s, ids)
    for version, (who, state) in enumerate(
        [
            (a, "in_progress"),
            (a, "open"),
            (b, "in_progress"),
            (b, "resolved"),
            (reporter, "open"),
        ],
        1,
    ):
        s.update_ticket(who, t["id"], state, version, "测试记录")
        with pytest.raises(DomainError, match="VERSION_CONFLICT"):
            s.update_ticket(who, t["id"], state, version, "迟到")
        verify(s, ids)
    queries = []
    event.listen(
        s.engine, "before_cursor_execute", lambda _c, _u, sql, *_a: queries.append(sql)
    )
    assert s.ticket_summary(a)["open"] == 7
    assert any("ticket_counts" in q for q in queries)
    assert not any("FROM tickets" in q for q in queries)


def test_counter_failure_rolls_back_draft_event_and_receipt(desk):
    s, ids = desk
    d = s.create_draft(ids["alpha-user"], "网络", "未连接")
    with s.engine.begin() as c:
        c.execute(
            text(
                "CREATE TRIGGER reject_total BEFORE INSERT ON ticket_counts BEGIN SELECT RAISE(ABORT,'no count'); END"
            )
        )
    from sqlalchemy.exc import IntegrityError

    with pytest.raises(IntegrityError):
        s.confirm_draft(ids["alpha-user"], d["id"], 1, "first")
    with s.engine.connect() as c:
        assert c.execute(text("SELECT status,version FROM drafts")).one() == (
            "editable",
            1,
        )
        for name in ["tickets", "ticket_events", "receipts", "ticket_counts"]:
            assert c.scalar(text(f"SELECT count(*) FROM {name}")) == 0


def test_parallel_writers_cannot_lose_a_delta(desk):
    s, ids = desk
    barrier = Barrier(8)

    def make(i):
        barrier.wait(timeout=10)
        return s.create_ticket(ids["alpha-user"], "终端", "同时报修", f"inc-{i}")[1]

    with ThreadPoolExecutor(max_workers=8) as pool:
        assert all(pool.map(make, range(8)))
    verify(s, ids)


def test_rebuild_imported_history_and_detect_mismatch(desk):
    from helpdesk.queue_counts import differences, rebuild

    s, ids = desk
    s.create_ticket(ids["alpha-user"], "终端", "中断", "once")
    with s.engine.begin() as c:
        c.execute(text("UPDATE ticket_counts SET total=total+10"))
        assert differences(c)
        rebuild(c)
        rebuild(c)
        assert not differences(c)
    verify(s, ids)
