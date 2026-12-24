import pytest
from fastapi.testclient import TestClient

from helpdesk.jobs import drain_local
from main import create_app


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("AI_MODE", "fake")
    monkeypatch.setenv("GRAPH_CHECKPOINT_PATH", str(tmp_path / "graph.db"))
    app = create_app(
        f"sqlite:///{tmp_path / 'api.db'}", jwt_secret="test-secret-long-" * 3
    )
    with TestClient(app) as client:
        yield client


def login(client, name):
    r = client.post("/auth/login", json={"username": name, "password": "DemoPass123!"})
    assert r.status_code == 200
    return {"Authorization": "Bearer " + r.json()["access_token"]}


def test_document_pipeline_api_permissions_and_version(client):
    user, agent, beta = [
        login(client, name) for name in ("alpha-user", "alpha-agent", "beta-agent")
    ]
    body = {"title": "测试网络手册", "text": "新版网络资料"}
    assert client.post("/documents/imports", headers=user, json=body).status_code == 403
    r = client.post("/documents/imports", headers=agent, json=body)
    assert r.status_code == 202, r.text
    job = r.json()
    assert client.get("/jobs/" + job["id"], headers=beta).status_code == 404
    drain_local(client.app.state.store)
    assert (
        client.get("/jobs/" + job["id"], headers=agent).json()["status"] == "completed"
    )
    docs = client.get("/documents", headers=user).json()
    assert any(d["id"] == job["doc_id"] for d in docs)
    assert all(
        d["id"] != job["doc_id"] for d in client.get("/documents", headers=beta).json()
    )


def test_graph_api_is_owned_and_does_not_commit_ticket(client):
    owner, peer = login(client, "alpha-user"), login(client, "alpha-peer")
    r = client.post(
        "/labs/graph/runs", headers=owner, json={"message": "教学用设备网络故障"}
    )
    assert r.status_code == 201, r.text
    run = r.json()
    assert run["status"] == "awaiting_review" and run["business_write"] is False
    path = "/labs/graph/runs/" + run["run_id"]
    assert client.get(path, headers=peer).status_code == 404
    assert (
        client.post(
            path + "/resume",
            headers=owner,
            json={"action": "approve", "expected_version": 1},
        ).json()["status"]
        == "approved"
    )
    assert client.get("/tickets", headers=owner).json() == []


def test_cursor_pagination_telemetry_and_no_training_content(client):
    headers = login(client, "alpha-user")
    for index in range(5):
        assert (
            client.post(
                "/tickets",
                headers=headers | {"Idempotency-Key": str(index)},
                json={"title": f"工单{index}", "description": "分页实验"},
            ).status_code
            == 201
        )
    page = client.get("/api/tickets?limit=2", headers=headers).json()
    assert len(page["items"]) == 2 and page["next_cursor"]
    second = client.get(
        "/api/tickets",
        params={"limit": 2, "cursor": page["next_cursor"]},
        headers=headers,
    ).json()
    assert not ({r["id"] for r in page["items"]} & {r["id"] for r in second["items"]})
    assert client.get("/api/tickets?limit=10001", headers=headers).status_code == 422
    response = client.get("/health")
    assert response.headers["x-request-id"]
    assert "helpdesk_http_requests_total" in client.get("/metrics").text
    assert client.get("/api/lessons").status_code == 404
    assert client.get("/api/lessons/not-a-lesson").status_code == 404
    assert client.get("/api/lesson-answers/05").status_code == 404
    assert client.get("/api/lesson-answers/not-an-answer").status_code == 404


def test_quota_rejection_is_counted_as_ai_failure(client, monkeypatch):
    from helpdesk.store import DomainError

    headers = login(client, "alpha-user")

    def reject(_uid):
        raise DomainError(429, "AI_QUOTA_EXCEEDED")

    monkeypatch.setattr(client.app.state.resources, "check_quota", reject)
    response = client.post(
        "/ai/draft", headers=headers, json={"message": "A100 无法联网"}
    )
    assert response.status_code == 429
    assert 'helpdesk_ai_failures_total{reason="429"} 1.0' in client.get("/metrics").text
    assert client.app.state.gate.snapshot()["active"] == 0


def test_ai_queue_disconnect_releases_waiter_without_starting_model(
    client, monkeypatch
):
    import asyncio

    import main
    from helpdesk.store import DomainError

    started = False

    async def must_not_generate(*args, **kwargs):
        nonlocal started
        started = True
        pytest.fail("Disconnected queued request must not start model generation")

    monkeypatch.setattr(main, "generate_draft", must_not_generate)
    user = client.app.state.store.authenticate("alpha-user", "DemoPass123!")
    endpoint = next(
        route.endpoint
        for route in client.app.routes
        if getattr(route, "path", "") == "/ai/draft"
    )
    gate = client.app.state.gate
    gate.capacity = 1

    async def scenario():
        class Request:
            disconnected = False

            async def is_disconnected(self):
                return self.disconnected

        request = Request()
        async with gate.enter("occupying-user"):
            task = asyncio.create_task(
                endpoint(main.AIInput(message="A100 无法联网"), user, request)
            )
            async with asyncio.timeout(2):
                while not gate.waiting:
                    await asyncio.sleep(0.005)
            request.disconnected = True
            with pytest.raises(DomainError, match="CLIENT_DISCONNECTED"):
                await asyncio.wait_for(task, 2)
            assert not gate.waiting
            assert gate.active == 1
        assert gate.active == 0

    asyncio.run(scenario())
    assert not started
    assert 'helpdesk_ai_failures_total{reason="499"} 1.0' in client.get("/metrics").text


def test_drafts_are_recoverable_by_current_owner_only_and_return_no_body(client):
    user = login(client, "alpha-user")
    peer = login(client, "alpha-peer")
    agent = login(client, "alpha-agent")
    beta = login(client, "beta-user")
    assert client.get("/api/drafts").status_code == 401
    body = {"title": "实验室网关", "description": "不应在列表暴露的故障详情"}
    d = client.post("/drafts", json=body, headers=user).json()
    for other in (peer, agent, beta):
        assert client.get("/api/drafts", headers=other).json()["items"] == []
    card = client.get("/api/drafts", headers=user).json()["items"][0]
    assert card["id"] == d["id"] and card["version"] == 1
    assert card["updated_at"] and card["status"] == "editable"
    assert set(card) == {"id", "title", "version", "status", "ticket_id", "updated_at"}
    item = client.get(f"/drafts/{card['id']}", headers=user).json()
    assert item["description"] == body["description"]
    ticket = client.post(
        f"/drafts/{card['id']}/confirm",
        headers={**user, "Idempotency-Key": "draft-reload-attempt"},
        json={"expected_version": 1},
    )
    assert ticket.status_code == 201
    assert client.get("/api/drafts?status=editable", headers=user).json()["items"] == []
    saved = client.get("/api/drafts?status=confirmed", headers=user).json()["items"]
    assert saved[0]["ticket_id"] == ticket.json()["id"] and saved[0]["version"] == 2
    assert client.get("/api/drafts", headers=agent).json()["items"] == []


def test_draft_pages_use_updated_time_then_id_and_keep_user_scope(client):
    from sqlalchemy import update

    from helpdesk.store import drafts, users

    user = login(client, "alpha-user")
    peer = login(client, "alpha-peer")
    store = client.app.state.store
    ids = [
        client.post(
            "/drafts", headers=user, json={"title": f"单{i}", "description": "情况"}
        ).json()["id"]
        for i in range(4)
    ]
    with store.engine.begin() as db:
        db.execute(update(drafts).values(updated_at="2026-01-01T00:00:00.000000+00:00"))
    first = client.get("/api/drafts?limit=2", headers=user).json()
    cursor = first["next_cursor"]
    assert cursor
    other = client.get("/api/drafts", headers=peer, params={"cursor": cursor}).json()
    assert other["items"] == []
    tail = client.get(
        "/api/drafts", headers=user, params={"limit": 2, "cursor": cursor}
    ).json()
    assert not tail["next_cursor"]
    assert [i["id"] for i in first["items"] + tail["items"]] == sorted(
        ids, reverse=True
    )
    target = min(ids)
    changed = client.patch(
        f"/drafts/{target}",
        headers=user,
        json={
            "title": "刚刚补充",
            "description": "重启后仍断网",
            "expected_version": 1,
        },
    )
    assert changed.status_code == 200
    assert client.get("/api/drafts", headers=user).json()["items"][0]["id"] == target
    for params in (
        {"limit": 0},
        {"limit": 101},
        {"cursor": "bad!"},
        {"status": "gone"},
    ):
        assert client.get("/api/drafts", headers=user, params=params).status_code == 422
    with store.engine.begin() as db:
        db.execute(
            update(users).where(users.c.username == "alpha-user").values(team_id="beta")
        )
    assert client.get("/api/drafts", headers=user).json()["items"] == []


def test_search_can_run_in_provider_mode_with_no_provider_or_writes(
    client, monkeypatch
):
    import main

    async def never(*args, **kwargs):
        raise AssertionError("manual lookup must not start a draft or model run")

    monkeypatch.setenv("AI_MODE", "langchain")
    monkeypatch.setattr(main, "generate_draft", never)
    headers = login(client, "alpha-user")
    saved = client.post(
        "/drafts", headers=headers, json={"title": "A100", "description": "现象不变"}
    ).json()
    path = "/api/manuals/search"
    response = client.post(path, headers=headers, json={"query": "A100 无法联网"})
    assert response.status_code == 200
    body = response.json()
    assert body["draft"] is None and body["mode"] == "retrieval"
    assert body["usage"] is None and body["metrics"]["model_calls"] == 0
    assert body["metrics"]["tool_calls"] == 1
    assert [s["id"] for s in body["sources"]] == ["alpha-network"]
    assert body["sources"][0]["excerpt_start"] == 0
    assert body["trace"][-1] == {"event": "reference_only", "saved": False}
    assert client.get("/drafts/" + saved["id"], headers=headers).json() == saved
    assert len(client.get("/api/drafts", headers=headers).json()["items"]) == 1
    assert client.get("/tickets", headers=headers).json() == []


def test_search_validates_the_body_and_never_accepts_a_new_identity(client):
    endpoint = "/api/manuals/search"
    assert client.post(endpoint, json={"query": "A100"}).status_code == 401
    auth = login(client, "alpha-user")
    for bad in (
        {"query": "  "},
        {"query": "p" * 501},
        {"query": "A100", "team_id": "beta"},
        {"query": "A100", "draft_id": "other"},
    ):
        assert client.post(endpoint, json=bad, headers=auth).status_code == 422
    assert client.get("/api/drafts", headers=auth).json()["items"] == []


def test_search_is_scoped_and_can_return_no_result(client):
    endpoint = "/api/manuals/search"
    prompt = {"query": "A100 网络 B200 打印"}
    for user, wanted in [
        ("alpha-user", "alpha-network"),
        ("beta-agent", "beta-printer"),
    ]:
        headers = login(client, user)
        data = client.post(endpoint, headers=headers, json=prompt).json()
        assert [hit["id"] for hit in data["sources"]] == [wanted]
        no_hit = client.post(
            endpoint, headers=headers, json={"query": "ZXQV9008"}
        ).json()
        assert no_hit["sources"] == [] and not no_hit["citations"]
        assert "未找到" in no_hit["answer"]


def test_scope_change_during_manual_read_does_not_return_old_snippets(
    client, monkeypatch
):
    from sqlalchemy import update

    from helpdesk.store import users

    headers = login(client, "alpha-user")
    store = client.app.state.store
    read = store.list_documents

    def changed(uid):
        original = read(uid)
        assert any(d["id"] == "alpha-network" for d in original)
        with store.engine.begin() as conn:
            conn.execute(update(users).where(users.c.id == uid).values(team_id="beta"))
        return original

    monkeypatch.setattr(store, "list_documents", changed)
    result = client.post("/api/manuals/search", headers=headers, json={"query": "A100"})
    assert result.status_code == 403
    assert result.json() == {"detail": "AI_SCOPE_CHANGED"}


def test_search_and_generation_saturate_independently(client):
    headers = login(client, "alpha-user")
    model_gate = client.app.state.gate
    search_gate = client.app.state.search_gate
    assert search_gate is not model_gate
    # Occupy the real gate without making a provider request.
    model_gate.active = model_gate.capacity
    model_gate.queue_size = 0
    r = client.post("/api/manuals/search", headers=headers, json={"query": "A100"})
    assert r.status_code == 200 and r.json()["sources"]
    search_gate.active = search_gate.capacity
    search_gate.queue_size = 0
    r = client.post("/api/manuals/search", headers=headers, json={"query": "A100"})
    assert r.status_code == 429 and r.json()["detail"] == "SEARCH_QUEUE_FULL"
    assert r.headers["Retry-After"] == "1"
    model_gate.active = 0
    assert (
        client.post(
            "/ai/draft", headers=headers, json={"message": "A100 无法联网"}
        ).status_code
        == 200
    )
