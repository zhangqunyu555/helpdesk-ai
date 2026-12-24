"""A matching excerpt may already be obsolete by the time a model replies."""

import asyncio

import pytest
from fastapi.testclient import TestClient

from helpdesk.ai_service import generate_draft
from helpdesk.jobs import drain_local
from helpdesk.store import DomainError, Store
from main import create_app

MESSAGE = "请生成报修草稿。一楼工位 A100 无法联网，引用手册关于网络指示灯的原文。"


@pytest.fixture
def desk(tmp_path):
    store = Store(f"sqlite:///{tmp_path / 'evidence.sqlite'}")
    store.seed_demo("synthetic-only-password")
    ids = [
        store.authenticate(name, "synthetic-only-password")["id"]
        for name in ("alpha-user", "alpha-agent")
    ]
    yield store, *ids
    store.engine.dispose()


def replace(store, agent):
    store.submit_document(
        agent, "网络排查（新版）", "已更新。由管理员完成设备登记。", "alpha-network"
    )
    assert drain_local(store)["completed"] == 1


@pytest.mark.parametrize("edit", [False, True])
def test_reference_change_between_search_and_model_write_rolls_back(
    desk, monkeypatch, edit
):
    store, uid, agent = desk
    existing = (
        store.create_draft(uid, "原始报修", "一楼工位 A100 无法联网") if edit else None
    )
    method = "update_draft" if edit else "create_draft"
    original = getattr(store, method)

    def replace_then_save(*args, **kwargs):
        replace(store, agent)
        return original(*args, **kwargs)

    monkeypatch.setattr(store, method, replace_then_save)
    args = (existing["id"], 1) if edit else ()
    with pytest.raises(DomainError, match="AI_SOURCE_CHANGED"):
        asyncio.run(generate_draft(store, uid, MESSAGE, *args))
    assert store.list_tickets(uid) == []
    if edit:
        assert store.get_draft(uid, existing["id"]) == existing
    else:
        assert store.page_drafts(uid)["items"] == []


def test_confirm_rechecks_but_existing_receipt_always_replays(desk):
    store, uid, agent = desk
    draft = asyncio.run(generate_draft(store, uid, MESSAGE))["draft"]
    ticket, _ = store.confirm_draft(uid, draft["id"], 1, "retry")
    replace(store, agent)
    assert store.confirm_draft(uid, draft["id"], 1, "retry") == (ticket, False)


def test_evidence_scoped_during_reopen_and_stale_confirmation(tmp_path):
    app = create_app(f"sqlite:///{tmp_path / 'api.db'}")
    with TestClient(app) as client:

        def auth(name):
            reply = client.post(
                "/auth/login", json={"username": name, "password": "DemoPass123!"}
            ).json()
            return {"Authorization": "Bearer " + reply["access_token"]}, reply["user"][
                "id"
            ]

        owner, _ = auth("alpha-user")
        peer, _ = auth("alpha-peer")
        _, agent = auth("alpha-agent")
        reply = client.post(
            "/ai/draft", headers=owner, json={"message": MESSAGE}
        ).json()
        assert reply["citations"]
        path = "/drafts/" + reply["draft"]["id"]
        evidence = path + "/evidence"
        assert client.get(evidence, headers=peer).status_code == 404
        first = client.get(evidence, headers=owner).json()
        assert first["version"] == 1 and first["items"][0]["current"]
        assert first["items"][0]["quote"] == reply["citations"][0]["quote"]
        replace(app.state.store, agent)
        stale = client.get(evidence, headers=owner).json()["items"][0]
        assert not stale["current"] and not stale.get("quote")
        confirm = owner | {"Idempotency-Key": "submit"}
        result = client.post(
            path + "/confirm", headers=confirm, json={"expected_version": 1}
        )
        assert (
            result.status_code == 409 and result.json()["detail"] == "AI_SOURCE_CHANGED"
        )
        assert client.get("/tickets", headers=owner).json() == []
        # A human revision must never inherit a model citation for different content.
        updated = client.patch(
            path,
            headers=owner,
            json={
                "expected_version": 1,
                "title": "人工核实",
                "description": "已核实现场断网，未做推断",
            },
        )
        assert updated.status_code == 200
        assert client.get(evidence, headers=owner).json() == {"version": 2, "items": []}
        assert (
            client.post(
                path + "/confirm", headers=confirm, json={"expected_version": 2}
            ).status_code
            == 201
        )


def test_ticket_reference_checks_permission_and_version(desk):
    store, uid, agent = desk
    item, _ = store.create_ticket(uid, "一号", "网络断开", "first")
    reference = {
        "source_type": "ticket",
        "source_id": item["id"],
        "version": 1,
        "quote": "网络断开",
    }
    peer = store.authenticate("alpha-peer", "synthetic-only-password")["id"]
    for user, quote in [(peer, "网络断开"), (uid, "错误原文")]:
        with pytest.raises(DomainError, match="AI_SOURCE_CHANGED"):
            store.create_draft(
                user, "二号", "A100", citations=[{**reference, "quote": quote}]
            )
    d = store.create_draft(uid, "二号", "A100", citations=[reference])
    store.update_ticket(agent, item["id"], "in_progress", 1)
    with pytest.raises(DomainError, match="AI_SOURCE_CHANGED"):
        store.confirm_draft(uid, d["id"], 1, "second")
    assert len(store.list_tickets(uid)) == 1
