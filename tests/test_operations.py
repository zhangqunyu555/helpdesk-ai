"""Public contracts observable at the deployment boundary."""

import json
import logging
import secrets

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import inspect
from sqlalchemy.exc import OperationalError

from helpdesk.store import Store
from main import create_app


def production(monkeypatch):
    for key in (
        "DEMO_PASSWORD",
        "SEED_DEMO",
        "OPENAI_API_KEY",
        "OPENAI_MODEL",
        "METRICS_TOKEN",
        "AI_MODE",
        "APP_ENV",
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("DATABASE_URL", "mysql+pymysql://api:local@127.0.0.1:1/dev")
    monkeypatch.setenv("REDIS_URL", "redis://127.0.0.1:1")
    monkeypatch.setenv("JWT_SECRET", secrets.token_urlsafe(48))


@pytest.mark.parametrize(
    "key,value",
    [
        ("APP_ENV", "prod123"),
        ("SEED_DEMO", "1"),
        ("DEMO_PASSWORD", "pw"),
        ("DATABASE_URL", "sqlite:///local.db"),
        ("DATABASE_URL", ""),
        ("JWT_SECRET", ""),
        ("JWT_SECRET", "short"),
        ("REDIS_URL", ""),
        ("METRICS_TOKEN", "short"),
        ("AI_MODE", "fake"),
        ("AI_MODE", "unknown"),
        ("AI_MODE", "langchain"),
    ],
)
def test_unsafe_settings_fail_before_network_access(monkeypatch, key, value):
    production(monkeypatch)
    monkeypatch.setenv(key, value)
    with pytest.raises(RuntimeError):
        create_app()


def test_no_automatic_ddl(tmp_path):
    store = Store(f"sqlite:///{tmp_path / 'empty.db'}", initialize=False)
    try:
        assert not store.ready()
        assert inspect(store.engine).get_table_names() == []
    finally:
        store.engine.dispose()


def test_deployment_hides_internals_and_probes_fail_cleanly(monkeypatch):
    production(monkeypatch)
    secret = secrets.token_urlsafe(42)
    monkeypatch.setenv("METRICS_TOKEN", secret)
    with TestClient(create_app()) as c:
        assert c.get("/health").status_code == 200
        r = c.get("/readyz")
        assert r.status_code == 503 and r.json() == {"status": "unavailable"}
        assert c.get("/metrics").status_code == 401
        assert (
            c.get("/metrics", headers={"Authorization": f"Bearer {secret}"}).status_code
            == 200
        )
        assert c.get("/docs").status_code == 404
        assert c.get("/labs/graph/runs/test").status_code == 404
        assert c.get("/api/info").json() == {
            "version": "1.0.0",
            "demo": False,
            "ai_mode": "off",
        }
        assert (
            c.post("/auth/login", json={"username": "a", "password": "b"}).status_code
            == 503
        )
    monkeypatch.delenv("METRICS_TOKEN")
    with TestClient(create_app()) as c:
        assert c.get("/metrics").status_code == 404


def test_redacted_validation_logging_and_unavailable_sql(tmp_path, caplog, monkeypatch):
    app = create_app(f"sqlite:///{tmp_path / 'hidden.db'}")
    with TestClient(app) as c, caplog.at_level(logging.INFO, logger="helpdesk.http"):
        assert c.get("/readyz").status_code == 200
        r = c.post(
            "/auth/login?note=confidential",
            json={"username": "unknown", "password": "private-input" * 40},
        )
        assert r.status_code == 422 and "private-input" not in r.text

        def broken(*args, **kwargs):
            raise OperationalError("db-secret", {}, Exception("db-secret"))

        monkeypatch.setattr(app.state.store, "authenticate", broken)
        failed = c.post(
            "/auth/login", json={"username": "sam", "password": "sensitive-password"}
        )
        assert failed.status_code == 503 and "db-secret" not in failed.text
        assert failed.headers["cache-control"] == "no-store"
        records = [r.getMessage() for r in caplog.records if r.name == "helpdesk.http"]
        assert all(
            secret not in str(records)
            for secret in (
                "confidential",
                "private-input",
                "sensitive-password",
                "db-secret",
            )
        )
        last = json.loads(records[-1])
        assert (
            last["route"] == "/auth/login"
            and last["request_id"] == failed.headers["x-request-id"]
        )
        assert last["status"] == 503 and last["duration_ms"] >= 0


def test_provision_and_rotate_password_invalidates_existing_token(
    tmp_path, monkeypatch
):
    from helpdesk.accounts import provision, reset_password
    from helpdesk.store import DomainError

    monkeypatch.setenv("SEED_DEMO", "0")
    monkeypatch.setenv("AI_MODE", "off")
    app = create_app(f"sqlite:///{tmp_path / 'desk.db'}")
    store = app.state.store
    with TestClient(app) as c:

        def login(password):
            return c.post("/auth/login", json={"username": "sam", "password": password})

        one, two = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        with pytest.raises(DomainError):
            provision(store, "sam", "one", "requester", "short")
        provision(store, "sam", "one", "requester", one)
        with pytest.raises(DomainError):
            provision(store, "sam", "two", "agent", two)
        reply = login(one).json()
        assert set(reply["user"]) == {"id", "username", "role", "team_id"}
        auth = {"Authorization": "Bearer " + reply["access_token"]}
        assert c.get("/auth/me", headers=auth).status_code == 200
        assert (
            c.post("/ai/draft", headers=auth, json={"message": "hello"}).status_code
            == 503
        )
        reset_password(store, "sam", two)
        assert c.get("/auth/me", headers=auth).status_code == 401
        assert login(one).status_code == 401
        assert login(two).status_code == 200


def test_limits_chunked_json_before_schema_validation(tmp_path):
    with TestClient(create_app(f"sqlite:///{tmp_path / 'size.db'}")) as c:
        for body in (b"x" * 1100000, iter([b"{" * 600000, b"y" * 600000])):
            r = c.post(
                "/auth/login",
                content=body,
                headers={"Content-Type": "application/json"},
            )
            assert r.status_code == 413
            assert r.headers["x-request-id"] and "BODY_TOO_LARGE" in r.text
        assert c.get("/health").status_code == 200


def test_backlog_metrics_track_pending_and_recovered_work_not_user_data(tmp_path):
    from helpdesk.jobs import drain_local

    app = create_app(f"sqlite:///{tmp_path / 'jobs.db'}")
    with TestClient(app) as c:
        user = app.state.store.authenticate("alpha-agent", "DemoPass123!")
        item = app.state.store.submit_document(
            user["id"], "private-name", "private-words"
        )
        metrics = c.get("/metrics").text
        assert "helpdesk_import_snapshot_up 1.0" in metrics
        assert 'helpdesk_import_jobs{status="queued"} 1.0' in metrics
        assert "helpdesk_import_unpublished 1.0" in metrics
        assert "helpdesk_import_oldest_queued_seconds" in metrics
        for value in ("private-name", "private-words", item["id"], user["username"]):
            assert value not in metrics
        drain_local(app.state.store)
        recovered = c.get("/metrics").text
        assert 'helpdesk_import_jobs{status="queued"} 0.0' in recovered
        assert "helpdesk_import_unpublished 0.0" in recovered
        assert "helpdesk_import_oldest_queued_seconds 0.0" in recovered


def test_timing_marks_are_per_request_and_exclude_raw_sql(tmp_path, caplog):
    with (
        TestClient(create_app(f"sqlite:///{tmp_path / 'timings.db'}")) as client,
        caplog.at_level(logging.INFO, logger="helpdesk.http"),
    ):
        token = client.post(
            "/auth/login", json={"username": "alpha-user", "password": "DemoPass123!"}
        ).json()["access_token"]
        response = client.post(
            "/api/manuals/search",
            headers={"Authorization": "Bearer " + token},
            json={"query": "synthetic-secret-query"},
        )
        assert response.status_code == 200
        no_db = client.get("/api/info")
        entries = [r.getMessage() for r in caplog.records if r.name == "helpdesk.http"]
        assert "synthetic-secret-query" not in str(entries) and token not in str(
            entries
        )
        assert "SELECT " not in str(entries)
        records = {json.loads(e)["request_id"]: json.loads(e) for e in entries}
        marks = records[response.headers["x-request-id"]]
        assert marks["sql_calls"] >= 3
        assert 0 <= marks["max_sql_ms"] <= marks["sql_ms"]
        assert (
            0
            <= marks["before_auth_ms"]
            <= marks["auth_end_ms"]
            <= marks["duration_ms"] + 0.1
        )
        assert records[no_db.headers["x-request-id"]]["sql_calls"] == 0
