"""Two Uvicorn processes with disposable databases and one capacity-limited HTTPS provider."""

import argparse
import asyncio
import hashlib
import json
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import time
from collections import Counter
from contextlib import AsyncExitStack, ExitStack, contextmanager
from pathlib import Path

import httpx
from benchmark import ROOT, project
from benchmarks.load import stats
from integration import dependencies
from local_provider import HOST, provider
from resilience import reconcile
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

# Same planner, before distributed generation leases.
PRE_LEASES = "f040b18474c518918cc9cf65d07741bd86bf0a54"
POST_LEASES = "8bde8a4c972f6d12f898bbde619b5bb1fa199990"
USERS = [f"visitor{i}" for i in range(8)]
SERVE = """
import socket, sys, uvicorn
from main import app
with socket.socket(fileno=int(sys.argv[1])) as sock:
    uvicorn.Server(uvicorn.Config(app, access_log=False, proxy_headers=False,
        log_level="error")).run(sockets=[sock])
"""


def stop(process):
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=12)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


@contextmanager
def instances(root, folder, urls, tls):
    # The app never receives the admin account or the user's API configuration.
    db = make_url(urls["MYSQL_TEST_URL"])
    if db.host != HOST or db.database != "helpdesk_test":
        raise ValueError("Expected the disposable integration database")
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(folder),
        "APP_ENV": "production",
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHON_DOTENV_DISABLED": "1",
        "LANGSMITH_TRACING": "false",
        "LANGCHAIN_TRACING_V2": "false",
        "DATABASE_URL": urls["MYSQL_TEST_URL"],
    }
    subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=root,
        env=env,
        check=True,
    )
    admin = create_engine(env["DATABASE_URL"], hide_parameters=True)
    key = secrets.token_hex(24)
    try:
        with admin.begin() as conn:
            conn.execute(
                text("CREATE USER 'desk'@'%' IDENTIFIED BY :secret"), {"secret": key}
            )
            # Compile the literal host wildcard for the current DBAPI paramstyle.
            conn.execute(
                text("GRANT SELECT, INSERT, UPDATE ON helpdesk_test.* TO 'desk'@'%'")
            )
    finally:
        admin.dispose()
    env["DATABASE_URL"] = db.set(username="desk", password=key).render_as_string(
        hide_password=False
    )
    password = secrets.token_urlsafe(28)
    # These processes get their own code from the checkout under test.
    subprocess.run(
        [
            sys.executable,
            "-c",
            """
import os
from helpdesk.accounts import provision
from helpdesk.store import Store
store=Store(os.environ["DATABASE_URL"],initialize=False)
for name in os.environ["PEOPLE"].split(","):
    provision(store,name,"lab","agent" if name=="handler" else "requester",os.environ["ONE_USE"])
store.engine.dispose()
""",
        ],
        cwd=root,
        env={**env, "ONE_USE": password, "PEOPLE": ",".join([*USERS, "handler"])},
        check=True,
    )
    with ExitStack() as stack:

        def spawn(args, values, **kwargs):
            proc = subprocess.Popen(
                [sys.executable, *args], cwd=root, env={**env, **values}, **kwargs
            )
            stack.callback(stop, proc)
            return proc

        worker = spawn(
            ["-m", "helpdesk.worker"], {"RABBITMQ_URL": urls["RABBITMQ_TEST_URL"]}
        )
        api_env = {
            **tls,
            "JWT_SECRET": secrets.token_urlsafe(48),
            "AI_MODE": "langchain",
            "AI_GUARDED_ONLY": "1",
            "AI_CONCURRENCY": "4",
            "AI_CLUSTER_CONCURRENCY": "2",
            "AI_PER_USER": "2",
            "REDIS_URL": urls["REDIS_TEST_URL"],
        }
        origins = []
        for i in range(2):
            with socket.socket() as sock:
                sock.bind((HOST, 0))
                fd = sock.fileno()
                api = spawn(["-c", SERVE, str(fd)], api_env, pass_fds=(fd,))
                url = f"http://{HOST}:{sock.getsockname()[1]}"
                origins.append(url)
                with httpx.Client(trust_env=False, timeout=2) as probe:
                    for _ in range(240):
                        if api.poll() is not None or worker.poll() is not None:
                            raise RuntimeError("An isolated runtime process exited")
                        try:
                            if probe.get(url + "/readyz").status_code == 200:
                                break
                        except httpx.HTTPError:
                            pass
                        time.sleep(0.25)
                    else:
                        raise TimeoutError("Local app not ready")
        sql = create_engine(env["DATABASE_URL"], hide_parameters=True)
        stack.callback(sql.dispose)
        yield origins, password, sql


async def login(client, name, password):
    response = await client.post(
        "/auth/login", json={"username": name, "password": password}
    )
    response.raise_for_status()
    return {"Authorization": "Bearer " + response.json()["access_token"]}


async def cross_process(clients, user, staff):
    left, right = clients
    job = await left.post(
        "/documents/imports",
        headers=staff,
        json={
            "title": "终端故障记录",
            "text": "X33 的 E217 表示网络连接断开。请记录网络灯的颜色。",
        },
    )
    job.raise_for_status()
    for _ in range(100):
        state = await right.get("/jobs/" + job.json()["id"], headers=staff)
        if state.json()["status"] == "completed":
            break
        await asyncio.sleep(0.4)
    else:
        raise RuntimeError("Worker did not publish manual")

    async def ask(client, msg, memory):
        response = await client.post(
            "/ai/draft", headers=user, json={"message": msg, "memory": memory}
        )
        response.raise_for_status()
        return response.json()

    first = await ask(
        left, "X33 频繁断网，报修地点还没确定。请报修。", {"keep_revision": "empty"}
    )
    if first["draft"] or not first["blocking_issues"]:
        raise RuntimeError("Missing site should block a draft")
    final = await ask(
        right,
        "地点已确认，在实验室。请补充报修草稿，并引用 E217 手册里要求记录的原句。",
        {"resume_revision": first["memory"]["context_revision"]},
    )
    if not (
        final["draft"]
        and final["memory"]["resumed"]
        and final["citations"]
        and final["citations"][0]["source_id"] == job.json()["doc_id"]
        and "记录网络灯的颜色" in final["citations"][0]["quote"]
        and all(
            t in final["draft"]["description"] for t in ("实验室", "X33", "频繁断网")
        )
    ):
        raise RuntimeError("Cross-instance facts or citation lost")
    draft = final["draft"]["id"]
    ids = []
    for api, code in ((left, 201), (right, 200)):
        res = await api.post(
            "/drafts/" + draft + "/confirm",
            json={"expected_version": 1},
            headers={**user, "Idempotency-Key": "confirm-" + draft},
        )
        if res.status_code != code:
            raise RuntimeError("Expected one creation then replay")
        ids.append(res.json()["id"])
    if ids[0] != ids[1]:
        raise RuntimeError("Duplicate confirmation")
    return {
        "confirmed": 1,
        "replayed": 1,
        "verified_citations": len(final["citations"]),
        "calls": [r["metrics"]["model_calls"] for r in (first, final)],
        "reported_tokens": [
            (r["usage"] or {}).get("total_tokens") for r in (first, final)
        ],
    }


async def run_load(origins, password, db, service, rounds):
    async with AsyncExitStack() as stack:
        clients = [
            await stack.enter_async_context(
                httpx.AsyncClient(base_url=o, trust_env=False, timeout=65)
            )
            for o in origins
        ]
        headers = [
            await login(clients[i % 2], u, password) for i, u in enumerate(USERS)
        ]
        staff = await login(clients[1], "handler", password)
        continuation = await cross_process(clients, headers[0], staff)
        before = service.snapshot()
        service.delay = 1.5
        records = []
        independent = []
        confirmed = set()

        async def ask(i, wave, stage):
            start = time.perf_counter()
            r = await clients[i % 2].post(
                "/ai/draft",
                headers=headers[i],
                json={
                    "message": f"实验室的 X33 频繁断网，请生成报修草稿。观察编号 {10 * wave + i}。"
                },
            )
            body = r.json()
            draft = body.get("draft")
            ok = (
                r.status_code == 200
                and bool(draft)
                and all(
                    fact in draft["description"]
                    for fact in ("实验室", "X33", "频繁断网", str(10 * wave + i))
                )
            )
            records.append(
                {
                    "wave": wave,
                    "stage": stage,
                    "index": i,
                    "server": i % 2,
                    "status": r.status_code,
                    "ms": round((time.perf_counter() - start) * 1000, 2),
                    "ok": ok,
                    "reason": body.get("detail"),
                    "retry_after": r.headers.get("retry-after"),
                    "tokens": (body.get("usage") or {}).get("total_tokens"),
                }
            )
            if ok:
                return draft["id"]
            if r.status_code == 429 and body.get("detail") == "AI_CLUSTER_BUSY":
                if r.headers.get("retry-after") != "1":
                    raise RuntimeError("Admission response omitted Retry-After")
                return None
            if r.status_code == 503 and body.get("detail") == "ai_generation_failed":
                return None
            raise RuntimeError("Unexpected generation outcome: " + str(r.status_code))

        async def search(i):
            await asyncio.sleep(0.2)
            start = time.perf_counter()
            r = await clients[i % 2].post(
                "/api/manuals/search", headers=headers[i], json={"query": "E217"}
            )
            independent.append(
                {
                    "status": r.status_code,
                    "ms": round((time.perf_counter() - start) * 1000, 2),
                    "ok": r.status_code == 200 and bool(r.json()["sources"]),
                }
            )

        for wave in range(1, rounds + 1):
            indices = range(len(USERS))
            drafts, *_ = await asyncio.gather(
                asyncio.gather(*(ask(i, wave, "burst") for i in indices)),
                asyncio.gather(*(search(i) for i in indices)),
            )
            # Only this fixture knows whether a 503 reflects a rejected call.
            # Never retry a production write based on HTTP status alone.
            missing = [i for i, did in enumerate(drafts) if did is None]
            if missing:
                with db.connect() as conn:
                    expected = len(confirmed) + 1 + len(drafts) - len(missing)
                    if conn.scalar(text("SELECT COUNT(*) FROM drafts")) != expected:
                        raise RuntimeError(
                            "Ambiguous outcome, refusing a second generation"
                        )
                await asyncio.sleep(2)
                service.delay = 0.15
                for offset in range(0, len(missing), 2):
                    group = missing[offset : offset + 2]
                    retried = await asyncio.gather(
                        *(ask(i, wave, "paced") for i in group)
                    )
                    for i, did in zip(group, retried, strict=True):
                        if not did:
                            raise RuntimeError("Paced recovery failed")
                        drafts[i] = did
                service.delay = 1.5
            for i, did in enumerate(drafts):
                api = clients[1 - i % 2]
                api.headers.update(headers[i])
                try:
                    confirmed.update(await reconcile(api, [did]))
                finally:
                    del api.headers["Authorization"]
            print(
                "wave",
                wave,
                stats(
                    [r for r in records if r["stage"] == "burst" and r["wave"] == wave]
                ),
                flush=True,
            )

        counts = {}
        with db.connect() as conn:
            for table in ("tickets", "receipts", "drafts", "ticket_events"):
                counts[table] = conn.scalar(text("SELECT COUNT(*) FROM " + table))
            counts["distinct_sources"] = conn.scalar(
                text("SELECT COUNT(DISTINCT source_draft_id) FROM tickets")
            )
            counts["confirmed"] = conn.scalar(
                text("SELECT COUNT(*) FROM drafts WHERE status='confirmed'")
            )
        if (
            set(counts.values()) != {len(confirmed) + 1}
            or len(confirmed) != rounds * len(USERS)
            or not all(r["ok"] for r in independent)
        ):
            raise RuntimeError("SQL or independent search audit mismatch")
        final = service.snapshot()
        if final["active"] or final["failed"]:
            raise RuntimeError("Local provider transport was unhealthy")
        bursts = [r for r in records if r["stage"] == "burst"]
        paced = [r for r in records if r["stage"] == "paced"]
        summary = {
            "continuation": continuation,
            "burst": stats(bursts),
            "paced": stats(paced),
            "read_only_search": stats(independent),
            "rejections": dict(Counter(r["reason"] for r in bursts if not r["ok"])),
            "measured_tokens": sum(r["tokens"] or 0 for r in records)
            if service.port
            else None,
            "rows_with_usage": sum(r["tokens"] is not None for r in records),
            "provider": {
                k: final[k] - before[k]
                for k in ("offered", "limited", "accepted", "failed")
            },
            "peak_accepted_at_provider": final["peak"],
            "sql": counts,
        }
        return summary, {"generations": records, "searches": independent}


def pinned_apps(cli, before, after):
    pair = cli.add_mutually_exclusive_group()
    for option, revision in (("--before", before), ("--after", after)):
        pair.add_argument(
            option,
            action="store_const",
            dest="revision",
            const=revision,
            help=f"Use the pinned application {revision[:8]} instead of the local checkout",
        )


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    pinned_apps(cli, PRE_LEASES, POST_LEASES)
    cli.add_argument(
        "--port",
        type=int,
        help="Real local model at 127.0.0.1 (otherwise a delayed scripted response)",
    )
    cli.add_argument("--tag", help="Identify the local model. Never provide secrets.")
    cli.add_argument("--rounds", type=int, choices=[1, 2, 3], default=3)
    cli.add_argument("--output", type=Path, required=True)
    opts = cli.parse_args()
    if opts.port is not None and (not opts.tag or not 1024 <= opts.port <= 65535):
        cli.error("Provide a loopback port above 1023 and a model tag")
    opts.output.mkdir(parents=True, exist_ok=False)
    revision = (
        opts.revision
        or subprocess.check_output(
            ["git", "rev-parse", "HEAD"], text=True, cwd=ROOT
        ).strip()
    )
    with (
        project(bool(opts.revision), revision=revision) as source,
        dependencies() as urls,
        tempfile.TemporaryDirectory(prefix="cluster-drill-") as folder,
        provider(folder, port=opts.port) as (tls, service),
        instances(source, folder, urls, tls) as (origins, password, db),
    ):
        report, raw = asyncio.run(run_load(origins, password, db, service, opts.rounds))
    report.update(
        revision=revision,
        harness={
            name: hashlib.sha256((ROOT / "scripts" / name).read_bytes()).hexdigest()
            for name in (
                "cluster_eval.py",
                "local_provider.py",
                "integration.py",
                "benchmark.py",
                "resilience.py",
                "benchmarks/load.py",
            )
        },
        synthetic=True,
        mode="local-model" if opts.port else "scripted",
        model=opts.tag if opts.port else None,
        processes=2,
        provider_limit=2,
        rounds=opts.rounds,
        offered_per_round=len(USERS),
        synthetic_burst_delay_s=None if opts.port else 1.5,
    )
    for name, item in (("summary", report), ("rows", raw)):
        (opts.output / (name + ".json")).write_text(
            json.dumps(item, indent=2, sort_keys=True) + "\n"
        )
    print(json.dumps(report, sort_keys=True))


if __name__ == "__main__":
    main()
