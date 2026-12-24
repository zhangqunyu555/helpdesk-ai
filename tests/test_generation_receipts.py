"""Idempotent manual and generated drafts, including ambiguous network outcomes."""

from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from helpdesk.schema import drafts, tickets
from main import create_app

BODY = {"message": "二楼会议室的 A100 无法联网，网络灯一直闪烁，帮我报修。"}
KEY = {"Idempotency-Key": "generation-1"}


@pytest.fixture
def two_clients(tmp_path):
    url = f"sqlite:///{tmp_path / 'shared.db'}"
    app = create_app(url)
    with TestClient(app) as first, TestClient(create_app(url)) as second:

        def auth(name):
            r = first.post(
                "/auth/login", json={"username": name, "password": "DemoPass123!"}
            )
            r.raise_for_status()
            return {"Authorization": "Bearer " + r.json()["access_token"]}

        yield app.state.store, first, second, auth("alpha-user"), auth("alpha-peer")


def test_replay_lost_model_response_on_other_api_returns_one_saved_draft(two_clients):
    store, left, right, owner, other = two_clients
    original = left.post("/ai/draft", headers=owner | KEY, json=BODY)
    assert original.status_code == 200 and original.json()["draft"]
    retry = right.post("/ai/draft", headers=owner | KEY, json=BODY)
    assert retry.status_code == 200
    assert retry.json()["draft"]["id"] == original.json()["draft"]["id"]
    assert (
        retry.json()["metrics"]["model_calls"]
        == retry.json()["metrics"]["tool_calls"]
        == 0
    )
    assert retry.json()["sources"] == retry.json()["citations"] == []
    assert retry.json()["usage"] is None
    assert retry.json()["saved_version"] == 1
    saved = right.get("/api/ai/receipt", headers=owner | KEY)
    assert saved.json() == {"draft": original.json()["draft"], "saved_version": 1}
    assert saved.headers["cache-control"] == "no-store"
    assert right.get("/api/ai/receipt", headers=other | KEY).status_code == 404
    assert right.get("/api/ai/receipt", headers=KEY).status_code == 401
    assert right.get("/api/ai/receipt", headers=owner).status_code == 422
    conflict = right.post(
        "/ai/draft", headers=owner | KEY, json={"message": "改用 B300"}
    )
    assert (
        conflict.status_code == 409
        and conflict.json()["detail"] == "IDEMPOTENCY_KEY_REUSED"
    )
    with store.engine.connect() as conn:
        assert conn.scalar(select(func.count()).select_from(drafts)) == 1
        assert conn.scalar(select(func.count()).select_from(tickets)) == 0


def test_two_requests_arriving_together_can_only_commit_one_draft(two_clients):
    store, left, right, owner, _ = two_clients

    def send(client):
        r = client.post("/ai/draft", headers=owner | KEY, json=BODY)
        assert r.status_code == 200, r.text
        return r.json()["draft"]["id"]

    with ThreadPoolExecutor(2) as pool:
        assert len(set(pool.map(send, [left, right]))) == 1
    with store.engine.connect() as db:
        assert db.scalar(select(func.count()).select_from(drafts)) == 1


def test_lookup_returns_current_content_but_preserves_original_saved_version(
    two_clients,
):
    _, left, right, owner, peer = two_clients
    d = left.post("/ai/draft", headers=owner | KEY, json=BODY).json()["draft"]
    body = {
        "message": "补充情况，已经检查过电源。",
        "draft_id": d["id"],
        "expected_version": 1,
    }
    second_key = {"Idempotency-Key": "Generation-1"}
    revised = right.post("/ai/draft", headers=owner | second_key, json=body)
    assert revised.status_code == 200 and revised.json()["draft"]["version"] == 2
    repeated = left.post("/ai/draft", headers=owner | second_key, json=body)
    assert repeated.status_code == 200 and repeated.json()["saved_version"] == 2
    latest = right.get("/api/ai/receipt", headers=owner | KEY).json()
    assert latest["saved_version"] == 1 and latest["draft"]["version"] == 2
    assert right.get("/api/ai/receipt", headers=peer | KEY).status_code == 404
    other_draft = left.post("/ai/draft", headers=peer | KEY, json=BODY).json()["draft"]
    assert other_draft["id"] != d["id"]


def test_replay_can_recover_after_memory_consumption_but_never_restores_context(
    two_clients,
):
    _, left, right, owner, _ = two_clients
    partial = {
        "message": "A100 无法联网，地点还没确定，请报修。",
        "memory": {"keep_revision": "empty"},
    }
    first = left.post("/ai/draft", headers=owner | KEY, json=partial).json()
    assert not first["draft"] and first["memory"]["context_revision"]
    assert left.get("/api/ai/receipt", headers=owner | KEY).status_code == 404
    body = {
        "message": "地点已确认，在二楼会议室。",
        "memory": {"resume_revision": first["memory"]["context_revision"]},
    }
    final = left.post("/ai/draft", headers=owner | KEY, json=body)
    assert final.status_code == 200 and final.json()["draft"]
    again = right.post("/ai/draft", headers=owner | KEY, json=body)
    assert again.status_code == 200 and again.json()["draft"] == final.json()["draft"]
    assert right.get("/api/memory", headers=owner).json()["context"]["value"] is None
    assert right.post("/ai/draft", headers=owner, json=body).status_code == 409


def test_failed_save_leaves_no_receipt_and_missing_keys_keep_old_behavior(
    two_clients, monkeypatch
):
    from helpdesk.errors import DomainError

    store, left, right, owner, _ = two_clients
    original = store._record_generation

    def stopped(*args):
        original(*args)
        raise DomainError(409, "SOURCE_CHANGED")

    monkeypatch.setattr(store, "_record_generation", stopped)
    assert left.post("/ai/draft", headers=owner | KEY, json=BODY).status_code == 409
    assert right.get("/api/ai/receipt", headers=owner | KEY).status_code == 404
    with store.engine.connect() as db:
        assert db.scalar(select(func.count()).select_from(drafts)) == 0
    assert right.post("/ai/draft", headers=owner | KEY, json=BODY).status_code == 200
    for invalid in ("", "wrong key", "z" * 129):
        assert (
            right.post(
                "/ai/draft", headers=owner | {"Idempotency-Key": invalid}, json=BODY
            ).status_code
            == 422
        )
    ids = {
        right.post("/ai/draft", headers=owner, json=BODY).json()["draft"]["id"]
        for _ in range(2)
    }
    assert len(ids) == 2


MANUAL = {"title": "会议室 A100", "description": "入口设备未连接到网络。"}


def test_manual_save_replay_is_scoped_and_does_not_undo_edits(two_clients):
    store, left, right, owner, peer = two_clients
    headers = owner | KEY
    first = left.post("/drafts", headers=headers, json=MANUAL)
    assert first.status_code == 201
    did = first.json()["id"]
    replay = right.post("/drafts", headers=headers, json=MANUAL)
    assert replay.status_code == 200 and replay.json() == first.json()
    receipt = "/api/drafts/receipt"
    assert right.get(receipt, headers=peer | KEY).status_code == 404
    assert right.get(receipt, headers=KEY).status_code == 401
    assert right.get(receipt, headers=owner).status_code == 422
    updated = right.patch(
        f"/drafts/{did}",
        headers=owner,
        json={**MANUAL, "expected_version": 1, "title": "更正后的设备描述"},
    )
    assert updated.status_code == 200 and updated.json()["version"] == 2
    saved = left.get(receipt, headers=headers)
    assert saved.headers["cache-control"] == "no-store"
    assert saved.json() == {"draft": updated.json(), "saved_version": 1}
    assert left.post("/drafts", headers=headers, json=MANUAL).json() == updated.json()
    for path, body in (
        ("/drafts", {**MANUAL, "description": "内容改变了"}),
        ("/ai/draft", BODY),
    ):
        conflict = right.post(path, headers=headers, json=body)
        assert conflict.status_code == 409
        assert conflict.json()["detail"] == "IDEMPOTENCY_KEY_REUSED"
    received = right.post("/drafts", headers=peer | KEY, json=MANUAL)
    assert received.status_code == 201 and received.json()["id"] != did
    assert left.get(receipt, headers=headers).json() == saved.json()
    with store.engine.connect() as db:
        assert db.scalar(select(func.count()).select_from(drafts)) == 2
        assert db.scalar(select(func.count()).select_from(tickets)) == 0


def test_two_manual_saves_cannot_duplicate_a_key_and_keys_are_optional(two_clients):
    store, left, right, owner, _ = two_clients

    def save(client):
        return client.post("/drafts", headers=owner | KEY, json=MANUAL)

    with ThreadPoolExecutor(2) as pool:
        responses = list(pool.map(save, (left, right)))
    assert sorted(resp.status_code for resp in responses) == [200, 201]
    assert len({resp.json()["id"] for resp in responses}) == 1
    changed = owner | {"Idempotency-Key": "Generation-1"}
    assert left.post("/drafts", headers=changed, json=MANUAL).status_code == 201
    for _ in range(2):
        assert left.post("/drafts", headers=owner, json=MANUAL).status_code == 201
    with store.engine.connect() as db:
        assert db.scalar(select(func.count()).select_from(drafts)) == 4


def test_failed_manual_write_rolls_back_the_key_and_the_draft(two_clients, monkeypatch):
    store, left, right, owner, _ = two_clients
    headers = owner | KEY
    record = store._record_generation

    from helpdesk.errors import DomainError

    def abort(*args):
        record(*args)
        if args[2]:
            raise DomainError(409, "SIMULATED_ROLLBACK")

    monkeypatch.setattr(store, "_record_generation", abort)
    stopped = left.post("/drafts", headers=headers, json=MANUAL)
    assert (
        stopped.status_code == 409 and stopped.json()["detail"] == "SIMULATED_ROLLBACK"
    )
    assert right.get("/api/drafts/receipt", headers=headers).status_code == 404
    with store.engine.connect() as db:
        assert db.scalar(select(func.count()).select_from(drafts)) == 0
    assert right.post("/drafts", headers=headers, json=MANUAL).status_code == 201
