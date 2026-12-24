"""Run through HTTP and verify the resulting ledger via an independent connection."""

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Barrier

import pytest
from fastapi.testclient import TestClient

from main import create_app


@pytest.fixture
def desk(tmp_path):
    path = tmp_path / "workflow.db"
    app = create_app(f"sqlite:///{path}", jwt_secret="test-ticket-events-" * 2)
    with (
        TestClient(app, raise_server_exceptions=False) as client,
        closing(sqlite3.connect(path)) as audit,
    ):
        # Reuse a second synthetic identity in the same team as the on-call agent.
        audit.execute("UPDATE users SET role='agent' WHERE username='alpha-peer'")
        audit.commit()
        accounts = {}
        for username in ("alpha-user", "alpha-agent", "alpha-peer", "beta-agent"):
            login = client.post(
                "/auth/login", json={"username": username, "password": "DemoPass123!"}
            )
            login.raise_for_status()
            accounts[username] = {
                "Authorization": "Bearer " + login.json()["access_token"]
            }
        yield client, accounts, audit


def create(client, user, key="report"):
    response = client.post(
        "/tickets",
        headers=user | {"Idempotency-Key": key},
        json={"title": "A100 断网", "description": "前台出现 E42"},
    )
    assert response.status_code == 201
    return "/tickets/" + response.json()["id"]


def step(client, path, who, state, version, note=""):
    return client.patch(
        path,
        headers=who,
        json={"expected_version": version, "status": state, "note": note},
    )


def test_second_operator_cannot_silently_finish_a_colleagues_work(desk):
    client, auth, sql = desk
    path = create(client, auth["alpha-user"])
    taken = client.patch(
        path,
        headers=auth["alpha-agent"],
        json={"status": "in_progress", "expected_version": 1},
    )
    assert taken.status_code == 200
    other = client.patch(
        path,
        headers=auth["alpha-peer"],
        json={"status": "resolved", "expected_version": 2},
    )
    assert other.status_code == 403 and other.json()["detail"] == "NOT_ASSIGNEE"
    assert sql.execute("SELECT status,version FROM tickets").fetchall() == [
        ("in_progress", 2)
    ]


def test_resolution_reopen_and_access_boundaries(desk):
    client, auth, sql = desk
    owner, oncall = auth["alpha-user"], auth["alpha-agent"]
    path = create(client, owner)
    closed = step(client, path, oncall, "resolved", 1, "不应跳过接单")
    assert closed.status_code == 409
    taken = step(client, path, oncall, "in_progress", 1)
    assert taken.status_code == 200
    assert (
        taken.json()["assignee_id"]
        == client.get("/auth/me", headers=oncall).json()["id"]
    )
    empty = step(client, path, oncall, "resolved", 2, " ")
    assert empty.status_code == 422 and empty.json()["detail"] == "NOTE_REQUIRED"
    assert step(client, path, oncall, "resolved", 2, "修复后已复测").status_code == 200
    assert step(client, path, oncall, "open", 3, "他人代重开").status_code == 409
    assert step(client, path, owner, "open", 2, "过时").status_code == 409
    assert step(client, path, owner, "open", 3, "").status_code == 422
    reopened = step(client, path, owner, "open", 3, "同一故障再次出现")
    assert reopened.status_code == 200
    assert reopened.json()["version"] == 4 and reopened.json()["assignee_id"] is None
    timeline = client.get(path + "/timeline", headers=owner)
    assert timeline.status_code == 200
    history = timeline.json()
    assert history["ticket"] == reopened.json()
    assert [e["kind"] for e in history["events"]] == [
        "created",
        "claimed",
        "resolved",
        "reopened",
    ]
    assert [e["version"] for e in history["events"]] == [1, 2, 3, 4]
    assert history["events"][1]["request_id"] == taken.headers["x-request-id"]
    assert history["events"][2]["note"] == "修复后已复测"
    assert history["events"][-1]["actor"] == "alpha-user"
    assert "authorization" not in timeline.text.lower()
    assert client.get(path + "/timeline", headers=auth["beta-agent"]).status_code == 404
    assert client.get(path + "/timeline").status_code == 401
    sql.execute("UPDATE users SET role='requester' WHERE username='alpha-peer'")
    sql.commit()
    assert client.get(path + "/timeline", headers=auth["alpha-peer"]).status_code == 404
    assert sql.execute("SELECT count(*) FROM ticket_events").fetchone()[0] == 4


def test_racing_claims_have_one_winner_and_persist_one_event(desk):
    client, auth, audit = desk
    path = create(client, auth["alpha-user"])
    start = Barrier(2)

    def claim(who):
        start.wait(timeout=5)
        return who, step(client, path, auth[who], "in_progress", 1)

    with ThreadPoolExecutor(max_workers=2) as pool:
        [(winner, ok), (loser, lost)] = sorted(
            pool.map(claim, ("alpha-agent", "alpha-peer")),
            key=lambda item: item[1].status_code,
        )
    assert [ok.status_code, lost.status_code] == [200, 409]
    assert lost.json()["detail"] == "VERSION_CONFLICT"
    assert audit.execute(
        "SELECT u.username,e.version FROM tickets t JOIN users u ON t.assignee_id=u.id "
        "JOIN ticket_events e ON (t.id=e.ticket_id AND t.version=e.version AND e.actor_id=u.id)"
    ).fetchall() == [(winner, 2)]
    assert audit.execute("SELECT count(*) FROM ticket_events").fetchone()[0] == 2
    assert step(client, path, auth[loser], "in_progress", 2).status_code == 403
    assert step(client, path, auth[winner], "in_progress", 2).status_code == 200
    assert (
        client.get("/api/tickets?mine=true", headers=auth[loser]).json()["items"] == []
    )
    assert (
        len(client.get("/api/tickets?mine=true", headers=auth[winner]).json()["items"])
        == 1
    )
    assert client.get("/api/tickets/summary", headers=auth[winner]).json() == {
        "open": 0,
        "in_progress": 1,
        "resolved": 0,
        "mine": 1,
    }
    assert (
        client.get("/api/tickets/summary", headers=auth["beta-agent"]).json()[
            "in_progress"
        ]
        == 0
    )
    assert (
        step(client, path, auth[winner], "open", 2, "交由下一班处理").status_code == 200
    )
    assert step(client, path, auth[loser], "in_progress", 3).status_code == 200
    assert audit.execute(
        "SELECT kind FROM ticket_events ORDER BY version"
    ).fetchall() == [("created",), ("claimed",), ("released",), ("claimed",)]


def test_audit_insert_failure_rolls_back_ticket_draft_and_receipt(desk):
    client, auth, db = desk
    headers = auth["alpha-user"]
    draft = client.post(
        "/drafts",
        headers=headers,
        json={"title": "网络故障", "description": "无法连接"},
    ).json()
    path = f"/drafts/{draft['id']}/confirm"

    def confirm(key):
        return client.post(
            path,
            headers=headers | {"Idempotency-Key": key},
            json={"expected_version": 1},
        )

    db.execute(
        "CREATE TRIGGER no_audit BEFORE INSERT ON ticket_events "
        "BEGIN SELECT RAISE(ABORT, 'injected failure'); END;"
    )
    db.commit()
    assert confirm("k1").status_code in (500, 503)
    assert db.execute("SELECT version,status,ticket_id FROM drafts").fetchall() == [
        (1, "editable", None)
    ]
    for table in ["tickets", "receipts", "ticket_events"]:
        assert db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0
    db.execute("DROP TRIGGER no_audit")
    db.commit()
    results = [confirm(key) for key in ("k1", "k1", "k2")]
    assert [r.status_code for r in results] == [201, 200, 200]
    assert db.execute("SELECT count(*) FROM receipts").fetchone()[0] == 2
    assert db.execute("SELECT kind,request_id FROM ticket_events").fetchall() == [
        ("created", results[0].headers["x-request-id"])
    ]


def test_search_and_summary_never_mix_requesters(desk):
    c, a, db = desk
    create(c, a["alpha-user"])
    create(c, a["alpha-user"], "second")
    db.execute("UPDATE users SET role='requester' WHERE username='alpha-peer'")
    db.commit()
    create(c, a["alpha-peer"], "separate")
    assert c.get("/api/tickets/summary", headers=a["alpha-user"]).json()["open"] == 2
    assert c.get("/api/tickets/summary", headers=a["alpha-agent"]).json()["open"] == 3
    assert c.get("/api/tickets?mine=true", headers=a["alpha-user"]).status_code == 403
    assert (
        c.get("/api/tickets?q=unrelated", headers=a["alpha-user"]).json()["items"] == []
    )
    assert c.get("/api/tickets?q=%25", headers=a["alpha-user"]).json()["items"] == []
    assert (
        len(c.get("/api/tickets?q=E42", headers=a["alpha-peer"]).json()["items"]) == 1
    )
