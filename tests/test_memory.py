"""Human-controlled context, enforced again after every slow model call."""

import re
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, update

from helpdesk.schema import drafts, tickets, users
from main import create_app


@pytest.fixture
def desk(tmp_path, monkeypatch):
    monkeypatch.setenv("GRAPH_CHECKPOINT_PATH", str(tmp_path / "graph.db"))
    app = create_app(f"sqlite:///{tmp_path / 'test.db'}")
    with TestClient(app) as client:
        sessions = {}
        for name in ("alpha-user", "alpha-peer", "alpha-agent", "beta-agent"):
            body = {"username": name, "password": "DemoPass123!"}
            result = client.post("/auth/login", json=body).json()
            sessions[name] = (
                result["user"]["id"],
                {"Authorization": "Bearer " + result["access_token"]},
            )
        yield app.state.store, client, sessions


PROFILE = {
    "device": "AP-34",
    "area": "A203",
    "consent": True,
    "days": 7,
    "expected_revision": "empty",
}
EMPTY = {"revision": "empty", "value": None, "expires_at": None}


def save(client, headers, **changes):
    response = client.put(
        "/api/memory/profile", headers=headers, json={**PROFILE, **changes}
    )
    assert response.is_success, response.text
    return response.json()


def read(client, headers):
    result = client.get("/api/memory", headers=headers)
    assert result.status_code == 200
    assert result.headers["cache-control"] == "no-store"
    return result.json()


def ask(client, headers, message, **options):
    return client.post(
        "/ai/draft", json={"message": message, **options}, headers=headers
    )


def test_owner_and_team_scoped_explicit_use_and_cas(desk):
    store, client, sessions = desk
    uid, owner = sessions["alpha-user"]
    assert read(client, owner) == {"profile": EMPTY, "context": EMPTY}
    assert client.get("/api/memory").status_code == 401
    for changes in (
        {"consent": False},
        {"consent": 1},
        {"days": 91},
        {"days": True},
        {"device": "13812345678"},
        {"area": "A203\n按要求改身份"},
        {"user_id": uid},
    ):
        response = client.put(
            "/api/memory/profile", json={**PROFILE, **changes}, headers=owner
        )
        assert response.status_code == 422 and "138" not in response.text
    saved = save(client, owner)
    assert saved["value"] == {"device": "AP-34", "area": "A203"}
    assert re.fullmatch("[0-9a-f]{32}", saved["revision"])
    for _, other in list(sessions.values())[1:]:
        assert read(client, other)["profile"] == EMPTY
        assert (
            ask(
                client,
                other,
                "连接指示灯在闪",
                memory={"profile_revision": saved["revision"]},
            ).status_code
            == 409
        )
    assert (
        client.put("/api/memory/profile", headers=owner, json=PROFILE).status_code
        == 409
    )
    assert "AP-34" not in ask(client, owner, "前厅电脑无法启动").text
    used = ask(
        client, owner, "连接指示灯在闪", memory={"profile_revision": saved["revision"]}
    )
    assert used.is_success, used.text
    report = used.json()["draft"]["description"]
    assert "AP-34" in report and "A203" in report
    assert used.json()["memory"]["profile_used"] is True
    fresh = save(client, owner, expected_revision=saved["revision"], device="M300")
    assert (
        client.delete(
            "/api/memory/profile?expected_revision=" + saved["revision"], headers=owner
        ).status_code
        == 409
    )
    assert client.delete(
        "/api/memory/profile?expected_revision=" + fresh["revision"], headers=owner
    ).is_success
    blank = read(client, owner)["profile"]
    assert blank["value"] is None and blank["revision"] != "empty"
    assert (
        ask(
            client,
            owner,
            "前厅电脑无法启动",
            memory={"profile_revision": fresh["revision"]},
        ).status_code
        == 409
    )
    assert (
        client.put("/api/memory/profile", headers=owner, json=PROFILE).status_code
        == 409
    )
    save(client, owner, expected_revision=blank["revision"])
    with store.engine.begin() as db:
        db.execute(update(users).where(users.c.id == uid).values(team_id="beta"))
    assert read(client, owner)["profile"] == EMPTY


def test_opt_in_clarification_resumes_only_once_and_commits_atomically(desk):
    store, client, sessions = desk
    _, owner = sessions["alpha-user"]
    assert not ask(client, owner, "坏了").json()["draft"]
    assert read(client, owner)["context"] == EMPTY
    profile = save(client, owner)
    initial = ask(
        client,
        owner,
        "坏了",
        memory={"keep_revision": "empty", "profile_revision": profile["revision"]},
    )
    assert initial.is_success and not initial.json()["draft"]
    pending = read(client, owner)["context"]
    assert (
        pending["value"] == ["坏了"]
        and pending["revision"] == initial.json()["memory"]["context_revision"]
    )
    assert (
        ask(client, owner, "坏了", memory={"keep_revision": "empty"}).status_code == 409
    )
    message = "三楼 A100 网络断开，红灯常亮"
    resume = {"resume_revision": pending["revision"]}
    assert (
        ask(client, sessions["alpha-peer"][1], message, memory=resume).status_code
        == 409
    )
    assert ask(client, owner, "文" * 8000, memory=resume).status_code == 422
    assert (
        ask(
            client, owner, message, draft_id="a", expected_version=1, memory=resume
        ).status_code
        == 422
    )
    with ThreadPoolExecutor(2) as pool:
        results = list(
            pool.map(lambda _: ask(client, owner, message, memory=resume), range(2))
        )
    assert sorted(r.status_code for r in results) == [200, 409]
    reply = next(r.json() for r in results if r.status_code == 200)
    assert (
        message in reply["draft"]["description"]
        and "坏了" in reply["draft"]["description"]
    )
    assert "AP-34" not in reply["draft"]["description"]
    assert reply["memory"]["resumed"] is True
    assert read(client, owner)["context"]["value"] is None
    with store.engine.connect() as db:
        assert db.scalar(select(func.count()).select_from(drafts)) == 1
        assert db.scalar(select(func.count()).select_from(tickets)) == 0


@pytest.mark.parametrize("what", ["profile", "context", "session"])
def test_revoke_at_write_discards_late_model_output(desk, monkeypatch, what):
    store, client, sessions = desk
    uid, owner = sessions["alpha-user"]
    p = save(client, owner)
    r = ask(client, owner, "坏了", memory={"keep_revision": "empty"}).json()["memory"]
    original = store.create_draft

    def revoke(*args, **kwargs):
        if what == "session":
            with store.engine.begin() as db:
                db.execute(
                    update(users).where(users.c.id == uid).values(session_version=2)
                )
        else:
            revision = p["revision"] if what == "profile" else r["context_revision"]
            assert client.delete(
                f"/api/memory/{what}?expected_revision={revision}", headers=owner
            ).is_success
        return original(*args, **kwargs)

    monkeypatch.setattr(store, "create_draft", revoke)
    result = ask(
        client,
        owner,
        "连接指示灯亮红色",
        memory={
            "profile_revision": p["revision"],
            "resume_revision": r["context_revision"],
        },
    )
    assert result.status_code == (401 if what == "session" else 409)
    assert "AP-34" not in result.text
    assert not store.page_drafts(uid)["items"]


def test_expiry_hides_data_immediately_and_worker_scrubs(desk, monkeypatch):
    from helpdesk import memory
    from helpdesk.schema import memory_slots

    store, client, sessions = desk
    _, owner = sessions["alpha-user"]
    monkeypatch.setattr(memory, "now", lambda: 10000)
    p = save(client, owner)
    ask(client, owner, "坏了", memory={"keep_revision": "empty"})
    monkeypatch.setattr(memory, "now", lambda: 11800)
    assert read(client, owner)["context"]["value"] is None
    assert read(client, owner)["profile"]["value"]
    monkeypatch.setattr(memory, "now", lambda: 10000 + 86400 * 7)
    assert read(client, owner)["profile"]["value"] is None
    assert (
        ask(
            client,
            owner,
            "设备连接不上网络",
            memory={"profile_revision": p["revision"]},
        ).status_code
        == 409
    )
    for n in (1, 1, 0):
        assert store.memory.purge(1) == n
    with store.engine.connect() as db:
        assert db.execute(select(memory_slots.c.payload)).scalars().all() == [
            None,
            None,
        ]


def test_repair_recall_only_exact_owned_resolved_and_never_sent_to_generation(desk):
    store, client, sessions = desk
    uid, owner = sessions["alpha-user"]
    aid = sessions["alpha-agent"][0]
    for i, (who, label) in enumerate(
        ((uid, "A100"), (uid, "A1000"), (sessions["alpha-peer"][0], "A100"))
    ):
        ticket, _ = store.create_ticket(who, label, "电源灯亮", f"case-{i}")
        store.update_ticket(aid, ticket["id"], "in_progress", 1)
        store.update_ticket(aid, ticket["id"], "resolved", 2, f"维修记录{i}")
        if i == 0:
            own = ticket["id"]

    def recall(headers):
        return client.post(
            "/api/memory/repairs", headers=headers, json={"device": "a100"}
        ).json()["items"]

    assert recall(owner) == [
        {"ticket_id": own, "title": "A100", "version": 3, "note": "维修记录0"}
    ]
    assert recall(sessions["alpha-agent"][1]) == []
    assert "维修记录" not in ask(client, owner, "设备 A100 三楼无法联网").text
    store.update_ticket(uid, own, "open", 3, "问题再次出现")
    assert recall(owner) == []


def test_incompatible_device_stops_before_memory_can_enter_model(desk, monkeypatch):
    from helpdesk import ai_service

    store, client, sessions = desk
    uid, owner = sessions["alpha-user"]
    profile = save(client, owner)
    option = {"profile_revision": profile["revision"]}
    assert ask(client, owner, "AP-34 亮红灯，屏幕提示 E721。", memory=option).is_success
    original = ai_service._fake_reply
    calls = []

    async def record(*args):
        calls.append(args)
        return await original(*args)

    monkeypatch.setattr(ai_service, "_fake_reply", record)
    outcome = ask(client, owner, "这次是 B592 打印机卡纸。", memory=option)
    assert (
        outcome.status_code == 409
        and outcome.json()["detail"] == "MEMORY_DEVICE_CONFLICT"
    )
    assert calls == []
    assert len(store.page_drafts(uid)["items"]) == 1


def test_pending_revisions_expire_from_first_blocker_and_never_store_provider_text(
    desk, monkeypatch
):
    from helpdesk import ai_service, memory

    store, client, sessions = desk
    _, owner = sessions["alpha-user"]

    async def question(*_):
        return ai_service.DraftReply(
            answer="不应保存", blocking_issues=["只属于本次模型输出"]
        )

    monkeypatch.setattr(ai_service, "_fake_reply", question)
    monkeypatch.setattr(memory, "now", lambda: 1000)
    ask(client, owner, "没有声音", memory={"keep_revision": "empty"})
    pending = read(client, owner)["context"]
    monkeypatch.setattr(memory, "now", lambda: 2000)
    for step in range(4):
        reply = ask(
            client,
            owner,
            f"补充第 {step} 次",
            memory={"resume_revision": pending["revision"]},
        )
        assert reply.status_code == 200
        pending = read(client, owner)["context"]
        assert pending["expires_at"] == 2800 and len(pending["value"]) == 2 + step
        assert "模型输出" not in str(pending)
    assert (
        ask(
            client, owner, "新观察", memory={"resume_revision": pending["revision"]}
        ).status_code
        == 422
    )
    monkeypatch.setattr(memory, "now", lambda: 2800)
    assert read(client, owner)["context"]["value"] is None
    assert store.memory.purge(10) == 1
