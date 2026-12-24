"""A live-traffic failure drill on a disposable stack. Never accepts a target URL."""

import argparse
import asyncio
import json
import re
import secrets
import subprocess
import sys
import time
from contextlib import AsyncExitStack
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent))
from benchmark import BASE, ROOT, add_gateway, project
from benchmarks.fixtures import sql
from benchmarks.load import join_timings, stats
from stack_check import gateway_url, stack

WINDOW = 6
RATE = 20
COUNT = WINDOW * RATE
WRITES = COUNT // 5


def summarize(rows):
    return stats(rows)


async def confirm(api, did):
    return await api.post(
        "/drafts/" + did + "/confirm",
        json={"expected_version": 1},
        headers={"Idempotency-Key": "confirm-" + did},
    )


async def reconcile(api, drafts):
    """Forget every initial response. Reconcile unknown outcomes using the same key."""
    seen = set()
    for did in drafts:
        first = await confirm(api, did)
        second = await confirm(api, did)
        if (
            first.status_code not in (200, 201)
            or second.status_code != 200
            or first.json()["id"] != second.json()["id"]
            or first.json()["id"] in seen
            or any(r.json()["source_draft_id"] != did for r in (first, second))
        ):
            raise RuntimeError("Replay must return one original ticket per draft")
        seen.add(first.json()["id"])
    return seen


async def prepare(api, n):
    ids = []
    for i in range(n):
        result = await api.post(
            "/drafts",
            json={
                "title": f"设备 A{100 + i}",
                "description": "故障演练，保留现场记录。",
            },
        )
        if result.status_code != 201:
            raise RuntimeError("Expected a new draft")
        ids.append(result.json()["id"])
    return ids


async def attempt(api, path, did=None):
    before = time.perf_counter()
    row = {"route": "confirm" if did else "detail", "status": "transport", "ok": False}
    try:
        r = await confirm(api, did) if did else await api.get(path)
        row.update(status=r.status_code, request_id=r.headers.get("X-Request-ID"))
        if did:
            row["ok"] = r.status_code == 201 and r.json()["source_draft_id"] == did
        else:
            row["ok"] = (
                r.status_code == 200 and r.json()["id"] == path.rsplit("/", 1)[1]
            )
    except httpx.HTTPError as exc:
        row["status"] = type(exc).__name__
    row["ms"] = round((time.perf_counter() - before) * 1000, 2)
    return row


async def during(api, path, drafts):
    start = time.monotonic()

    async def scheduled(i):
        await asyncio.sleep(max(0, start + i / RATE - time.monotonic()))
        elapsed = round(time.monotonic() - start, 4)
        data = await attempt(api, path, drafts[i // 5] if i % 5 == 0 else None)
        return {"at": elapsed, **data}

    return await asyncio.gather(*(scheduled(i) for i in range(COUNT)))


async def probes(api, path, active, rows, start):
    while active.is_set():
        at = round(time.monotonic() - start, 4)
        rows.append({"at": at, **await attempt(api, path)})
        await asyncio.sleep(0.2)


async def wait_healthy(api, path, timeout=85):
    end = time.monotonic() + timeout
    hits = 0
    while time.monotonic() < end:
        try:
            if (await api.get("/readyz")).status_code == 200 and (
                await attempt(api, path)
            )["ok"]:
                hits += 1
                if hits == 3:
                    return
            else:
                hits = 0
        except httpx.HTTPError:
            hits = 0
        await asyncio.sleep(0.2)
    raise TimeoutError("Did not observe three consecutive healthy reads")


def switch(compose, service):
    if service == "api":
        # Select an existing container from this random Compose project only.
        instance = compose("ps", "-q", "api").splitlines()[0]
        if not re.fullmatch(r"[0-9a-f]{64}", instance):
            raise RuntimeError("Invalid disposable instance identifier")

        def toggle(up):
            args = ["start"] if up else ["stop", "--time", "10"]
            subprocess.run(
                ["docker", *args, instance],
                check=True,
                timeout=35,
                stdout=subprocess.DEVNULL,
            )
    else:

        def toggle(up):
            if up:
                compose("start", service)
            else:
                compose("stop", "-t", "12", service)

    return toggle


async def submit_guides(staff):
    pending = []
    for i in range(8):
        code = f"K{310 + i}"
        res = await staff.post(
            "/documents/imports",
            json={
                "title": code + " 交接",
                "text": code + " 由现场值班人员保留处理时间。",
            },
        )
        if res.status_code != 202:
            raise RuntimeError("Failed to enqueue a broker-outage job")
        job = res.json()
        pending.append((code, job["id"], job["doc_id"]))
    for _, jid, _ in pending:
        if (await staff.get("/jobs/" + jid)).json()["status"] != "queued":
            raise RuntimeError("Expected jobs to stay queued while the broker is down")
    return pending


async def verify_guides(staff, user, outsider, jobs):
    end = time.monotonic() + 120
    for code, jid, doc_id in jobs:
        while (await staff.get("/jobs/" + jid)).json()["status"] != "completed":
            if time.monotonic() > end:
                raise TimeoutError("Jobs did not drain")
            await asyncio.sleep(0.4)
        for actor in (user, outsider):
            response = await actor.post("/api/manuals/search", json={"query": code})
            if response.status_code != 200 or [
                d["id"] for d in response.json()["sources"]
            ] != ([doc_id] if actor is user else []):
                raise RuntimeError(
                    "Document unavailable or visible outside the target team"
                )


def create_user(compose, name, team, role):
    password = secrets.token_urlsafe(24)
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
    return password


async def fault(service, compose, user, staff, outsider, path):
    drafts = await prepare(user, WRITES)
    toggle = await asyncio.to_thread(switch, compose, service)
    active = asyncio.Event()
    active.set()
    transition = []
    pending = []
    clock = time.monotonic()
    watch = asyncio.create_task(probes(user, path, active, transition, clock))
    restored = False
    try:
        await asyncio.sleep(0.5)
        await asyncio.to_thread(toggle, False)
        down = time.monotonic()
        # Probe both liveness and readiness while authenticated traffic continues.
        ready = (await user.get("/readyz")).status_code
        health = (await user.get("/health")).status_code
        login = None
        if service == "redis":
            login = (
                await user.post(
                    "/auth/login",
                    json={"username": "reporter", "password": "unavailable"},
                )
            ).status_code
            if login != 503:
                raise RuntimeError(
                    "Login should refuse service without the shared limiter"
                )
        if service == "rabbit":
            pending = await submit_guides(staff)
        rows = await during(user, path, drafts)
        restart = time.monotonic()
        await asyncio.to_thread(toggle, True)
        restored = True
        await wait_healthy(user, path)
        healthy = time.monotonic()
        if pending:
            await verify_guides(staff, user, outsider, pending)
        drained = time.monotonic()
    finally:
        active.clear()
        await watch
        if not restored:
            await asyncio.to_thread(toggle, True)
    confirmed = await reconcile(user, drafts)
    timings = join_timings(
        rows,
        await asyncio.to_thread(compose, "logs", "--no-color", "--tail", "800", "api"),
    )
    info = {
        "health_http": health,
        "ready_http": ready,
        "login_http": login,
        "stopped_at_s": round(down - clock, 3),
        "start_command_at_s": round(restart - clock, 3),
        "recovery_s": round(healthy - restart, 3),
        "queued_then_searchable": len(pending),
        "all_searchable_s": round(drained - restart, 3) if pending else None,
        "during_outage": summarize(rows),
        "read": summarize([r for r in rows if r["route"] == "detail"]),
        "write": summarize([r for r in rows if r["route"] == "confirm"]),
        "timings": timings,
        "background_reads": summarize(transition),
        "reconciled": len(confirmed),
    }
    return info, {"outage": rows, "probes": transition}, confirmed


async def drill(compose, opts):
    url = gateway_url(compose)
    async with AsyncExitStack() as stack:

        async def customer(name, team="blue", role="requester"):
            pw = await asyncio.to_thread(create_user, compose, name, team, role)
            client = await stack.enter_async_context(
                httpx.AsyncClient(
                    base_url=url,
                    trust_env=False,
                    timeout=10,
                    limits=httpx.Limits(max_connections=30, keepalive_expiry=2),
                )
            )
            r = await client.post(
                "/auth/login", json={"username": name, "password": pw}
            )
            if r.status_code != 200:
                raise RuntimeError("Disposable login failed")
            client.headers["Authorization"] = "Bearer " + r.json()["access_token"]
            return client

        user = await customer("reporter")
        staff = await customer("handler", role="agent")
        outsider = await customer("outsider", team="green", role="agent")
        seed = await prepare(user, 1)
        ids = await reconcile(user, seed)
        path = "/tickets/" + next(iter(ids))
        await wait_healthy(user, path)
        if (await outsider.get(path)).status_code != 404:
            raise RuntimeError("Other team could read a ticket")
        results = {}
        for name in ("api", "rabbit", "redis", "db"):
            info, raw, confirmed = await fault(
                name, compose, user, staff, outsider, path
            )
            if not ids.isdisjoint(confirmed):
                raise RuntimeError("Reused ticket from an earlier failure drill")
            ids.update(confirmed)
            results[name] = info
            (opts.output / (name + ".json")).write_text(
                json.dumps(raw, indent=2) + "\n"
            )
            print(name, json.dumps(info), flush=True)
        if (await outsider.get(path)).status_code != 404:
            raise RuntimeError("Other team could read a ticket after recovery")
        snapshot = (await staff.get("/api/tickets/summary")).json()
        if snapshot["open"] != len(ids):
            raise RuntimeError("Operator counts differ from unique tickets")
        values = await asyncio.to_thread(
            sql,
            compose,
            """
            SELECT COUNT(*),COUNT(DISTINCT source_draft_id) FROM tickets;
            SELECT COUNT(*) FROM receipts;
            SELECT COUNT(*) FROM drafts WHERE status='confirmed';
            SELECT COUNT(*) FROM ticket_events WHERE kind='created';
            SELECT COUNT(*) FROM documents WHERE is_current=1;
            SELECT COUNT(*) FROM document_jobs WHERE status='completed';""",
        )
        counts = list(map(int, values.split()))
        if counts != [len(ids)] * 5 + [8, 8] or len(ids) != 1 + 4 * WRITES:
            raise RuntimeError("SQL counts or job recovery mismatch")
        return {
            "before": opts.before,
            "replicas": opts.replicas,
            "gateway": True,
            "revision": opts.revision,
            "synthetic": True,
            "rate": RATE,
            "seconds": WINDOW,
            "results": results,
            "unique_tickets": len(ids),
            "sql": dict(
                zip(
                    [
                        "tickets",
                        "sources",
                        "receipts",
                        "confirmed",
                        "events",
                        "manuals",
                        "jobs",
                    ],
                    counts,
                    strict=True,
                )
            ),
        }


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--before", action="store_true")
    cli.add_argument("--replicas", type=int, choices=(1, 2), default=2)
    cli.add_argument("--output", type=Path, required=True)
    opts = cli.parse_args()
    opts.revision = (
        BASE
        if opts.before
        else subprocess.check_output(
            ["git", "rev-parse", "HEAD"], text=True, cwd=ROOT
        ).strip()
    )
    opts.output.mkdir(parents=True, exist_ok=False)
    with project(opts.before) as root:
        add_gateway(root)
        with stack(root, opts.replicas, gateway=True) as (compose, _):
            report = asyncio.run(drill(compose, opts))
    (opts.output / "summary.json").write_text(json.dumps(report, indent=2) + "\n")


if __name__ == "__main__":
    main()
