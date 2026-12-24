from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from main import create_app


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("AI_MODE", "fake")
    monkeypatch.setenv("SEED_DEMO", "1")
    application = create_app(
        f"sqlite:///{tmp_path / 'api.db'}",
        jwt_secret="test-only-secret-" * 4,
        demo_password="DemoPass123!",
    )
    with TestClient(application) as test_client:
        yield test_client
    application.state.store.engine.dispose()


def auth(client, username="alpha-user"):
    response = client.post(
        "/auth/login", json={"username": username, "password": "DemoPass123!"}
    )
    assert response.status_code == 200
    return {"Authorization": "Bearer " + response.json()["access_token"]}


def test_login_and_input_boundaries(client):
    assert client.get("/").status_code == 200
    assert client.get("/api/info").json()["ai_mode"] == "fake"
    assert client.get("/api/info").json()["database"] == "sqlite"
    assert client.get("/tickets").status_code == 401
    assert (
        client.get("/tickets", headers={"Authorization": "Bearer forged"}).status_code
        == 401
    )
    assert (
        client.post(
            "/auth/login", json={"username": "alpha-user", "password": "wrong"}
        ).status_code
        == 401
    )
    headers = auth(client) | {"Idempotency-Key": "input"}
    for body in [
        {"title": "  ", "description": "设备故障"},
        {"title": "故障", "description": "  "},
        {"title": "故障", "description": "说明", "team_id": "beta"},
    ]:
        assert client.post("/tickets", headers=headers, json=body).status_code == 422


def test_manual_create_replay_permissions_and_processing(client):
    owner = auth(client)
    body = {"title": "  网络异常 ", "description": "A100 无法联网"}
    response = client.post(
        "/tickets", headers=owner | {"Idempotency-Key": "manual"}, json=body
    )
    assert response.status_code == 201
    ticket = response.json()
    assert ticket["title"] == "网络异常"
    assert ticket["team_id"] == "alpha"
    replay = client.post(
        "/tickets", headers=owner | {"Idempotency-Key": "manual"}, json=body
    )
    assert replay.status_code == 200 and replay.json()["id"] == ticket["id"]
    for username in ("alpha-peer", "beta-user", "beta-agent"):
        headers = auth(client, username)
        assert (
            client.get(f"/tickets/{ticket['id']}", headers=headers).status_code == 404
        )
        assert client.get("/tickets", headers=headers).json() == []
    path = f"/tickets/{ticket['id']}"
    assert (
        client.patch(
            path, headers=owner, json={"status": "in_progress", "expected_version": 1}
        ).status_code
        == 403
    )
    agent = auth(client, "alpha-agent")
    assert client.get(path, headers=agent).status_code == 200
    update = client.patch(
        path, headers=agent, json={"status": "in_progress", "expected_version": 1}
    )
    assert update.status_code == 200
    assert (
        client.patch(
            path, headers=agent, json={"status": "resolved", "expected_version": 1}
        ).status_code
        == 409
    )
    assert (
        client.patch(
            path,
            headers=agent,
            json={"status": "resolved", "expected_version": 2, "note": "复测恢复"},
        ).status_code
        == 200
    )


def test_ai_draft_edit_confirm_and_concurrent_retries(client):
    owner = auth(client)
    result = client.post(
        "/ai/draft",
        headers=owner,
        json={
            "message": "设备 A100-42 无法联网，网络指示灯闪烁，错误码 E42，今天早上发生，已经重启一次。"
        },
    )
    assert result.status_code == 200, result.text
    payload = result.json()
    assert payload["mode"] == "fake"
    draft = payload["draft"]
    assert draft is not None and payload["trace"]
    assert client.get("/tickets", headers=owner).json() == []
    peer = auth(client, "alpha-peer")
    assert client.get(f"/drafts/{draft['id']}", headers=peer).status_code == 404
    response = client.patch(
        f"/drafts/{draft['id']}",
        headers=owner,
        json={
            "title": "更新后的故障",
            "description": draft["description"],
            "expected_version": draft["version"],
        },
    )
    assert response.status_code == 200
    newer = response.json()
    path = f"/drafts/{draft['id']}/confirm"
    stale = client.post(
        path,
        headers=owner | {"Idempotency-Key": "old"},
        json={"expected_version": draft["version"]},
    )
    assert stale.status_code == 409

    def confirm(number):
        return client.post(
            path,
            headers=owner | {"Idempotency-Key": f"confirm-{number}"},
            json={"expected_version": newer["version"]},
        )

    with ThreadPoolExecutor(max_workers=8) as pool:
        responses = list(pool.map(confirm, range(12)))
    assert all(response.status_code in (200, 201) for response in responses)
    assert sum(response.status_code == 201 for response in responses) == 1
    assert len({response.json()["id"] for response in responses}) == 1
    assert len(client.get("/tickets", headers=owner).json()) == 1
    assert (
        client.patch(
            f"/drafts/{draft['id']}",
            headers=owner,
            json={
                "title": "已确认不应修改",
                "description": "测试",
                "expected_version": newer["version"] + 1,
            },
        ).status_code
        == 409
    )


def test_real_ai_requires_configuration_and_version_pair(client, monkeypatch):
    headers = auth(client)
    assert (
        client.post(
            "/ai/draft",
            headers=headers,
            json={"message": "故障", "draft_id": "missing"},
        ).status_code
        == 422
    )
    monkeypatch.setenv("AI_MODE", "langchain")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    response = client.post(
        "/ai/draft", headers=headers, json={"message": "A100 无法联网"}
    )
    assert response.status_code == 503
    assert client.get("/tickets", headers=headers).json() == []
