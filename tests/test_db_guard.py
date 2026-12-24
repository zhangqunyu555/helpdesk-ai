"""Connectivity loss must not turn a pool into an unbounded request queue."""

import asyncio
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock

from fastapi.testclient import TestClient

from helpdesk.db_guard import DatabaseGuard
from main import create_app


def failure(code=2003, *, ping=False, lost=False):
    return SimpleNamespace(
        original_exception=Exception(code, "redacted"),
        is_disconnect=lost,
        is_pre_ping=ping,
    )


def test_disconnect_detection_ignores_failed_statement_or_recycled_socket():
    store = SimpleNamespace(ready=Mock(return_value=True))
    guard = DatabaseGuard(store)
    for code in (1062, 1213, 1205, 1064, 1045):
        guard.on_error(failure(code))
    guard.on_error(failure(2006, ping=True, lost=True))
    guard.probe()
    store.ready.assert_not_called()
    assert not guard.open
    guard.on_error(failure(lost=True, code=0))
    assert guard.open
    guard.probe()
    assert not guard.open
    store.ready.assert_called_once()


def test_stale_success_does_not_clear_new_disconnect():
    def interleaved():
        guard.on_error(failure(2013))
        return True

    store = SimpleNamespace(ready=interleaved)
    guard = DatabaseGuard(store)
    guard.on_error(failure())
    guard.probe()
    assert guard.open
    store.ready = lambda: False
    guard.probe()
    assert guard.open
    store.ready = lambda: True
    guard.probe()
    assert not guard.open


def test_watch_uses_one_background_probe_and_drains_on_shutdown():
    async def check():
        entered = Event()
        release = Event()

        def probe():
            entered.set()
            return release.wait(3)

        store = SimpleNamespace(ready=Mock(side_effect=probe))
        guard = DatabaseGuard(store)
        guard.on_error(failure())
        stop = asyncio.Event()
        watch = asyncio.create_task(guard.watch(stop, period=0.005))
        try:
            assert await asyncio.to_thread(entered.wait, 2)
            await asyncio.sleep(0.025)
            assert guard.open and store.ready.call_count == 1
        finally:
            stop.set()
            release.set()
            await asyncio.wait_for(watch, 2)
        assert not guard.open

    asyncio.run(check())


def test_rejects_before_sql_and_restores_only_after_fresh_probe(tmp_path, monkeypatch):
    app = create_app(f"sqlite:///{tmp_path / 'test.db'}")
    store, guard = app.state.store, app.state.db_guard
    login = {"username": "alpha-user", "password": "DemoPass123!"}
    with TestClient(app) as client:
        token = client.post("/auth/login", json=login).json()["access_token"]
        header = {"Authorization": "Bearer " + token}
        assert client.get("/tickets", headers=header).status_code == 200
        with monkeypatch.context() as m:
            blocked = Mock(side_effect=AssertionError("SQL while open"))
            m.setattr(store, "get_user", blocked)
            m.setattr(store, "authenticate", blocked)
            m.setattr("main.backlog", blocked)
            m.setattr(store, "ready", lambda: False)
            guard.on_error(failure())
            assert client.get("/health").status_code == 200
            assert client.get("/readyz").status_code == 503
            assert client.get("/tickets").status_code == 401
            for result in (
                client.get("/tickets", headers=header),
                client.post("/auth/login", json=login),
            ):
                assert result.status_code == 503
                assert result.json() == {"detail": "STORE_UNAVAILABLE"}
                assert result.headers["Retry-After"] == "1"
            metrics = client.get("/metrics").text
            assert "helpdesk_import_snapshot_up 0.0" in metrics
            assert "helpdesk_db_circuit_open 1.0" in metrics
            assert "helpdesk_db_refused_total 2.0" in metrics
            blocked.assert_not_called()
        guard.probe()
        assert client.get("/auth/me", headers=header).status_code == 200
        assert "helpdesk_db_circuit_open 0.0" in client.get("/metrics").text
