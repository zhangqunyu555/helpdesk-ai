"""Black-box failure drills. Uses a new local Compose project, never a supplied URL."""

import argparse
import json
import math
import os
import secrets
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from http.client import HTTPConnection
from pathlib import Path
from threading import Barrier

from init_env import ROOT, generate, write


@contextmanager
def stack(root=ROOT, replicas=1, *, gateway=False):
    # Keep caller credentials, provider settings and the user's .env out of this drill.
    project = "deskcheck" + secrets.token_hex(6)
    env = {
        k: v for k, v in os.environ.items() if not k.startswith(("DESK_", "COMPOSE_"))
    }
    values = generate()
    image = project + ":test"
    values.update(DESK_IMAGE=image, DESK_PORT="0")
    with tempfile.TemporaryDirectory(prefix="desk-verify-") as folder:
        secret_file = Path(folder) / "test.env"
        write(secret_file, values)

        def compose(*args, stdin=None, timeout=180, quiet=True):
            result = subprocess.run(
                [
                    "docker",
                    "compose",
                    "-p",
                    project,
                    "-f",
                    str(root / "compose.yaml"),
                    *(["-f", str(root / "compose.ha.yaml")] if gateway else []),
                    "--env-file",
                    str(secret_file),
                    *args,
                ],
                env=env,
                cwd=root,
                input=stdin,
                stdout=subprocess.PIPE if quiet else None,
                text=True,
                timeout=timeout,
                check=True,
            )
            return (result.stdout or "").strip()

        print(f"Isolated Compose project: {project}", flush=True)
        built = False
        try:
            compose("build", "api", timeout=1800, quiet=False)
            built = True
            compose(
                "up",
                "-d",
                "--no-build",
                "--pull",
                "missing",
                "--scale",
                f"api={replicas}",
                "--wait",
                "--wait-timeout",
                "155",
                timeout=360,
            )
            yield compose, values["DESK_METRICS_TOKEN"]
        except (subprocess.CalledProcessError, AssertionError, TimeoutError):
            compose("ps", "--all", quiet=False)
            raise
        finally:
            compose("down", "--volumes", "--remove-orphans", "--timeout", "6")
            if built:
                subprocess.run(
                    ["docker", "image", "rm", image],
                    env=env,
                    check=True,
                    stdout=subprocess.DEVNULL,
                )
            print("Removed isolated containers, volumes and image tag.", flush=True)


def eventually(probe, timeout=60):
    until = time.monotonic() + timeout
    while time.monotonic() < until:
        try:
            if probe():
                return
        except (TimeoutError, ConnectionError, urllib.error.URLError):
            pass
        time.sleep(0.4)
    raise TimeoutError("Service did not reach expected state")


def gateway_url(compose):
    host = compose("port", "gateway", "8080")
    if not host.startswith("127.0.0.1:") or not host.split(":")[1].isdigit():
        raise RuntimeError("Expected a private loopback gateway")
    return "http://" + host


def api_url(compose, index=1):
    host = compose("port", "--index", str(index), "api", "8000")
    assert host.startswith("127.0.0.1:") and host.split(":")[1].isdigit()
    return "http://" + host


def burst(base, token, call):
    """Bounded duplicate-submit experiment on the isolated Compose instance only."""
    threads, rounds = 8, 16
    durations = []
    codes = Counter()
    tickets = set()

    def submit(did, barrier):
        connection = HTTPConnection(base.removeprefix("http://"), timeout=15)
        try:
            barrier.wait(timeout=15)
            start = time.perf_counter()
            connection.request(
                "POST",
                f"/drafts/{did}/confirm",
                '{"expected_version":1}',
                {
                    "Authorization": "Bearer " + token,
                    "Idempotency-Key": "batch-" + did,
                    "Content-Type": "application/json",
                },
            )
            response = connection.getresponse()
            body = response.read()
            elapsed = (time.perf_counter() - start) * 1000
            assert response.status in (200, 201), f"unexpected status {response.status}"
            return response.status, json.loads(body)["id"], elapsed
        finally:
            connection.close()

    with ThreadPoolExecutor(max_workers=threads) as pool:
        for i in range(rounds):
            item = call(
                "/drafts",
                token,
                {
                    "title": f"Test station {i}",
                    "description": "Duplicate submit scenario",
                },
                code=201,
            )
            barrier = Barrier(threads)
            results = [pool.submit(submit, item["id"], barrier) for _ in range(threads)]
            batch = [future.result() for future in results]
            statuses = Counter(status for status, _, _ in batch)
            assert statuses == {201: 1, 200: threads - 1}, statuses
            codes.update(statuses)
            unique = {tid for _, tid, _ in batch}
            assert len(unique) == 1 and tickets.isdisjoint(unique)
            tickets.update(unique)
            durations.extend(dt for _, _, dt in batch)
            assert (
                len(call("/tickets/" + batch[0][1] + "/timeline", token)["events"]) == 1
            )
    assert call("/api/tickets/summary", token)["open"] == rounds
    durations.sort()
    stats = {
        "concurrent_clients": threads,
        "rounds": rounds,
        "requests": len(durations),
        "statuses": dict(codes),
        "unique_tickets": len(tickets),
        "latency_ms": {
            f"p{p}": round(durations[math.ceil(len(durations) * p / 100) - 1], 2)
            for p in [50, 95, 99]
        },
    }
    print(
        "PASS  duplicate submit bursts " + json.dumps(stats, sort_keys=True), flush=True
    )


def drill(compose, metrics_token, *, browser=False):
    base = api_url(compose)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def call(path, token=None, body=None, *, key=None, code=200, method=None):
        headers = {}
        if token:
            headers["Authorization"] = "Bearer " + token
        if key:
            headers["Idempotency-Key"] = key
        if body is not None:
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(
            base + path,
            data=json.dumps(body).encode() if body is not None else None,
            headers=headers,
            method=method,
        )
        try:
            result = opener.open(request, timeout=12)
        except urllib.error.HTTPError as exc:
            result = exc
        with result:
            if code is None:
                return result.status
            assert result.status == code, (
                f"{path}: got {result.status}, expected {code}"
            )
            assert result.headers["X-Request-ID"]
            if "application/json" in result.headers.get("Content-Type", ""):
                return json.load(result)
            return result.read().decode()

    def create_user(name, team, role):
        password = secrets.token_urlsafe(32)
        compose(
            "exec",
            "-T",
            "api",
            "python",
            "-m",
            "helpdesk.accounts",
            "create",
            name,
            "--team",
            team,
            "--role",
            role,
            "--password-stdin",
            stdin=password + "\n",
        )
        return {"username": name, "password": password}

    def account(name, team, role):
        return call("/auth/login", body=create_user(name, team, role))["access_token"]

    def ready():
        return call("/readyz", code=None) == 200

    assert ready()
    assert compose("exec", "-T", "api", "id", "-u") == "10001"
    assert not call("/api/info")["demo"]
    assert "/assets/" in call("/")
    call("/metrics", code=401)
    call("/docs", code=404)
    call(
        "/auth/login",
        body={"username": "alpha-user", "password": "DemoPass123!"},
        code=401,
    )
    request = account("reporter", "field", "requester")
    staff = account("engineer", "field", "agent")
    outsider = account("remote", "other", "agent")
    print(
        "PASS  non-root API, empty production profile, protected metrics and accounts",
        flush=True,
    )
    draft = call(
        "/drafts",
        request,
        {"title": "A100 device", "description": "E17 loopback smoke test"},
        code=201,
    )
    path = "/drafts/" + draft["id"] + "/confirm"
    first = call(path, request, {"expected_version": 1}, key="confirm-01", code=201)
    compose("restart", "api")
    # Ephemeral ports can change when Docker restarts the same container.
    base = api_url(compose)
    eventually(ready)
    replay = call(path, request, {"expected_version": 1}, key="confirm-01")
    assert first["id"] == replay["id"]
    ticket = "/tickets/" + first["id"]
    assert len(call("/api/tickets", request)["items"]) == 1
    assert len(call(ticket + "/timeline", request)["events"]) == 1
    call(ticket, outsider, code=404)
    call(
        ticket, staff, {"expected_version": 1, "status": "in_progress"}, method="PATCH"
    )
    call(
        ticket,
        staff,
        {"expected_version": 2, "status": "resolved", "note": "Switch port replaced"},
        method="PATCH",
    )
    call(
        ticket,
        request,
        {"expected_version": 3, "status": "open", "note": "Recurred after 5 minutes"},
        method="PATCH",
    )
    assert [e["kind"] for e in call(ticket + "/timeline", request)["events"]] == [
        "created",
        "claimed",
        "resolved",
        "reopened",
    ]
    print(
        "PASS  API restart, confirmation replay, one ticket, cross-team 404 and four history entries",
        flush=True,
    )

    compose("stop", "-t", "6", "rabbit")
    assert ready()
    assert call("/documents", request) == []
    job = call(
        "/documents/imports",
        staff,
        {"title": "A100 guide", "text": "A100 E17 网络故障，记录设备编号并报修。"},
        code=202,
    )
    entry = "/jobs/" + job["id"]
    assert call(entry, staff)["status"] == "queued"
    call(entry, outsider, code=404)
    metrics = call("/metrics", metrics_token)
    assert "helpdesk_http_requests_total" in metrics
    assert 'helpdesk_import_jobs{status="queued"} 1.0' in metrics
    assert "helpdesk_import_unpublished 1.0" in metrics
    compose("start", "rabbit")
    eventually(lambda: call(entry, staff)["status"] == "completed", 100)
    assert len(call("/documents", request)) == 1
    assert 'helpdesk_import_jobs{status="queued"} 0.0' in call(
        "/metrics", metrics_token
    )
    assert call("/documents", outsider) == []
    response = call("/api/manuals/search", request, {"query": "A100 E17"})
    assert response["sources"][0]["id"] == job["doc_id"]
    assert len(call("/documents/" + job["doc_id"] + "/versions", staff)) == 1
    print(
        "PASS  broker outage, queued SQL outbox, worker recovery and authorized search",
        flush=True,
    )

    compose("stop", "-t", "6", "redis")
    call("/health")
    call("/readyz", code=503)
    call(
        "/auth/login",
        body={"username": "reporter", "password": "unavailable"},
        code=503,
    )
    assert len(call("/documents", request)) == 1
    compose("start", "redis")
    eventually(ready)
    print(
        "PASS  Redis outage, liveness 200, readiness 503, SQL fallback, login guarded, recovery",
        flush=True,
    )

    compose("stop", "-t", "12", "db")
    call("/health")
    call("/readyz", code=503)
    call("/api/tickets", request, code=503)
    assert "helpdesk_import_snapshot_up 0.0" in call("/metrics", metrics_token)
    compose("start", "db")
    eventually(ready)
    assert len(call(ticket + "/timeline", request)["events"]) == 4
    assert len(call("/documents", request)) == 1
    # API readiness only proves a usable DB and Redis. The worker has its own
    # connection pool and retry clock. Exercise a fresh write before the UI drill.
    started = time.monotonic()
    fresh = call(
        "/documents/imports",
        staff,
        {"title": "Recovery guide K531", "text": "K531 记录重启时间和状态。"},
        code=202,
    )

    def published():
        state = call("/jobs/" + fresh["id"], staff)["status"]
        assert state in ("queued", "completed"), state
        return state == "completed"

    eventually(published, timeout=90)
    assert {item["id"] for item in call("/documents", request)} == {
        job["doc_id"],
        fresh["doc_id"],
    }
    recovered = call("/api/manuals/search", request, {"query": "K531"})
    assert recovered["sources"][0]["id"] == fresh["doc_id"]
    print(
        "PASS  fresh publish and search after MySQL recovery "
        f"({time.monotonic() - started:.2f}s from submit to observed search)",
        flush=True,
    )
    compose(
        "exec",
        "-T",
        "api",
        "python",
        "-m",
        "helpdesk.accounts",
        "reset",
        "reporter",
        "--password-stdin",
        stdin=secrets.token_urlsafe(36) + "\n",
    )
    call("/auth/me", request, code=401)
    print(
        "PASS  MySQL restart, durable tickets and documents, password rotation revokes old token",
        flush=True,
    )

    burst(base, account("load", "isolated", "requester"), call)
    if browser:
        credentials = {
            role: create_user("web-" + role, "web", role)
            for role in ("requester", "agent")
        }
        subprocess.run(
            ["node", "frontend/scripts/verify-stack.cjs"],
            cwd=ROOT,
            timeout=120,
            text=True,
            input=json.dumps({"url": base, "users": credentials}),
            check=True,
        )


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Run checks without -O")
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument(
        "--browser",
        action="store_true",
        help="also run Playwright with fresh non-demo accounts",
    )
    args = cli.parse_args()
    with stack() as app:
        drill(*app, browser=args.browser)
