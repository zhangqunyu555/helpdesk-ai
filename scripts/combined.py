"""Run real loopback inference during a seeded mixed HTTP load and live manual imports.

Two host API processes share disposable MySQL, Redis and RabbitMQ. The capacity
fixture terminates local HTTPS and never forwards credentials to the model.
No generated draft is auto-confirmed. The background manual flows have their
own explicit scripted confirmation, replay, claim and resolution.
"""

import argparse
import asyncio
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
from contextlib import AsyncExitStack
from pathlib import Path

import httpx
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.benchmarks import fixtures, scenarios
from scripts.benchmarks.load import mix, stats
from scripts.load_report import combine

RATE = 10
CADENCE = 15
PUBLICATION_INTERVAL = 30


def incident(i):
    part = i * 17 % 200
    device, code = f"A{100 + part}", f"E{1000 + part}"
    site = scenarios.PRODUCTS[i % len(scenarios.PRODUCTS)].site
    lookup = i % 4 < 2
    question = (
        f"{site}的 {device} 频繁断网，指示灯一直闪烁，屏幕显示 {code}。"
        "请保留地点、设备和现象，生成待确认的报修草稿。"
    )
    if lookup:
        question += "请引用手册中要求保留故障时间的原句。"
    return {
        "site": site,
        "device": device,
        "code": code,
        "lookup": lookup,
        "message": question,
        "manual": f"guide{part:05d}",
        "requester": f"r{i % 40:05d}",
    }


def assessment(task, row):
    text = row.get("text") or ""
    facts = all(x in text for x in (task["site"], task["device"], task["code"], "断网"))
    grounded = any(
        ref.get("source_id") == task["manual"]
        and ref.get("version") == 1
        and "保留故障时间与设备编号" in ref.get("quote", "")
        for ref in row.get("refs", [])
    )
    return {
        "facts": facts,
        "citation": grounded,
        "ok": bool(
            row["status"] == 200
            and row.get("readback")
            and facts
            and (not task["lookup"] or grounded)
        ),
    }


def check_meter(entry):
    proxy, usage = entry["proxy"], entry["model_usage"]
    if (
        any(type(n) is not int or n < 0 for n in (*usage.values(), *proxy.values()))
        or proxy["accepted"] + proxy["limited"] != proxy["offered"]
        or proxy["accepted"] != usage["reported"] + usage["unreported"]
        or not proxy["accepted"]
        or proxy["active"]
        or proxy["failed"]
        or not 1 <= proxy["peak"] <= entry["provider_limit"]
    ):
        raise ValueError("Invalid local model pressure or usage")


def check_observations(entry, observations):
    """A completed application request and a metered generation need not coincide."""
    check_meter(entry)
    count = entry["proxy"]["accepted"]
    if [r["sequence"] for r in observations] != list(range(1, count + 1)):
        raise ValueError("Missing or repeated model response")
    for row in observations:
        if (
            row["outcome"] != "completed"
            or not 0 <= row["ms"] < float("inf")
            or any(
                type(row[k]) is not int or row[k] < 0
                for k in ("input", "output", "tool_calls")
            )
        ):
            raise ValueError("Missing or invalid per-call usage")
    for key in ("input", "output"):
        if sum(r[key] for r in observations) != entry["model_usage"][key]:
            raise ValueError("Per-call usage does not reconcile")


def harness():
    paths = sorted(
        [
            Path(__file__),
            *ROOT.glob("scripts/benchmarks/*.py"),
            *(
                ROOT / "scripts" / name
                for name in (
                    "cluster_eval.py",
                    "local_provider.py",
                    "integration.py",
                    "benchmark.py",
                )
            ),
        ]
    )
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in paths}


def verify_window(raw, seconds):
    ai, documents = raw["ai"], raw["imports"]
    for rows, interval in ((ai, CADENCE), (documents, PUBLICATION_INTERVAL)):
        if [r["i"] for r in rows] != list(range(seconds // interval)):
            raise ValueError("Missing or reordered activity")
    for i, row in enumerate(ai):
        if row["case"] != incident(i) or any(
            row[k] != v for k, v in assessment(incident(i), row).items()
        ):
            raise ValueError("AI outcome does not match saved draft evidence")
    if any(
        r["ok"]
        != (
            r["status"] == 202
            and r.get("visible_to_owner", False)
            and r.get("hidden_from_peer", False)
        )
        for r in documents
    ):
        raise ValueError("Wrong publication visibility")
    if (
        raw["traffic"]["planned"] != seconds * RATE
        or raw["traffic"]["window_s"] != seconds
    ):
        raise ValueError("Incomplete HTTP load")
    asked = [r for r in ai if r["case"]["lookup"]]
    return {
        "traffic": combine([raw["traffic"]]),
        "generation": stats(ai),
        "saved": sum(bool(r["saved"]) for r in ai),
        "read_back_from_peer": sum(r["readback"] for r in ai),
        "facts": sum(r["facts"] for r in ai),
        "requested_citations": len(asked),
        "matched_requested_citations": sum(r["citation"] for r in asked),
        "imports": stats(documents),
        "max_start_lag_ms": {
            name: max(r["lag_ms"] for r in rows)
            for name, rows in (("ai", ai), ("imports", documents))
        },
    }


def statements(db, trusted_sql):
    """Only the project's fixed seed and audit SQL. One connection keeps @ph."""
    out = []
    with db.begin() as conn, conn.connection.cursor() as cursor:
        for query in trusted_sql.split(";"):
            if query.strip():
                cursor.execute(query)
                if cursor.description:
                    out.extend(
                        "\t".join(str(v) for v in row) for row in cursor.fetchall()
                    )
    return "\n".join(out)


def bulk(root, db, env, scale):
    def run(query):
        return statements(db, query)

    if (
        run("SELECT (SELECT COUNT(*) FROM tickets)+(SELECT COUNT(*) FROM documents)")
        != "0"
    ):
        raise RuntimeError("Unexpected existing business data")
    run("""INSERT INTO users(id,username,team_id,role,password_hash)
        SELECT 'bench-seed','bench-seed','control','requester',password_hash
        FROM users WHERE username='handler'""")

    def rebuild(module):
        subprocess.run(
            [sys.executable, "-m", module, "--rebuild-offline"],
            env=env,
            cwd=root,
            timeout=900,
            check=True,
        )

    fixtures.populate(run, scale, rebuild)


def auth(tokens, user):
    return {"Authorization": "Bearer " + tokens[user]}


async def ask(clients, tokens, i):
    task = incident(i)
    client, peer = clients[i % 2], clients[1 - i % 2]
    headers = auth(tokens, task["requester"])
    row = {"case": task, "saved": False, "readback": False}
    started = time.monotonic()
    try:
        response = await client.post(
            "/ai/draft", headers=headers, json={"message": task["message"]}
        )
        row.update(
            status=response.status_code,
            ms=round((time.monotonic() - started) * 1000, 3),
        )
        if response.status_code == 200:
            data = response.json()
            draft = data.get("draft")
            if draft:
                row.update(
                    saved=True,
                    text=draft["title"] + "\n" + draft["description"],
                    refs=data["citations"],
                )
                check = await peer.get("/drafts/" + draft["id"], headers=headers)
                row["readback"] = check.status_code == 200 and all(
                    check.json()[k] == draft[k]
                    for k in ("id", "version", "title", "description")
                )
            row["tools"] = [
                e["name"] for e in data.get("trace", ()) if e["event"] == "tool"
            ]
            row["tokens"] = (data.get("usage") or {}).get("total_tokens")
        else:
            detail = (
                response.json().get("detail")
                if "application/json" in response.headers.get("content-type", "")
                else None
            )
            if (
                isinstance(detail, str)
                and detail.replace("_", "").isalnum()
                and len(detail) < 70
            ):
                row["reason"] = detail
    except httpx.HTTPError as error:
        row["error"] = type(error).__name__
        row.setdefault("status", "error")
    row.setdefault("ms", round((time.monotonic() - started) * 1000, 3))
    row.update(assessment(task, row))
    return row


async def publish(clients, tokens, i):
    side = i % 2
    owner = auth(tokens, f"a0{side}")
    code = f"Z{900 + i}"
    started = time.monotonic()
    row = {"ok": False, "status": "error"}
    try:
        response = await clients[side].post(
            "/documents/imports",
            headers=owner,
            json={
                "title": code + " 使用说明",
                "text": code + " 检修时请记录信号灯颜色与工位。",
            },
        )
        row["status"] = response.status_code
        if response.status_code == 202:
            job = response.json()
            while time.monotonic() - started < 60:
                status = await clients[1 - side].get(
                    "/jobs/" + job["id"], headers=owner
                )
                if status.status_code == 200 and status.json()["status"] == "completed":
                    for who, key in (
                        (side, "visible_to_owner"),
                        (1 - side, "hidden_from_peer"),
                    ):
                        res = await clients[1 - who].post(
                            "/api/manuals/search",
                            headers=auth(tokens, f"r0000{who}"),
                            json={"query": code},
                        )
                        if res.status_code != 200:
                            row["read_error"] = res.status_code
                            break
                        ids = [v["id"] for v in res.json()["sources"]]
                        if who != side and job["doc_id"] in ids:
                            raise RuntimeError("Manual escaped its team")
                        row[key] = ids == ([job["doc_id"]] if who == side else [])
                    row["ok"] = bool(
                        row.get("visible_to_owner") and row.get("hidden_from_peer")
                    )
                    break
                await asyncio.sleep(0.4)
    except httpx.HTTPError as error:
        row["error"] = type(error).__name__
    row["ms"] = round((time.monotonic() - started) * 1000, 3)
    return row


async def exercise(origins, tokens, seconds):
    from benchmark import phase

    async with AsyncExitStack() as stack:
        clients = [
            await stack.enter_async_context(
                httpx.AsyncClient(
                    base_url=url,
                    trust_env=False,
                    timeout=60,
                    limits=httpx.Limits(keepalive_expiry=2),
                )
            )
            for url in origins
        ]
        start = time.monotonic()

        async def timed(fn, i, offset):
            at = start + offset
            await asyncio.sleep(max(0, at - time.monotonic()))
            delay = round((time.monotonic() - at) * 1000, 3)
            row = await fn(clients, tokens, i)
            print(fn.__name__, i, row["status"], row["ok"], row["ms"], flush=True)
            return {"i": i, "at_s": offset, "lag_ms": delay, **row}

        traffic, ai, manuals = await asyncio.gather(
            phase(origins, tokens, mix(RATE, seconds), seconds),
            asyncio.gather(
                *(timed(ask, i, 2 + i * CADENCE) for i in range(seconds // CADENCE))
            ),
            asyncio.gather(
                *(
                    timed(publish, i, 6 + i * PUBLICATION_INTERVAL)
                    for i in range(seconds // PUBLICATION_INTERVAL)
                )
            ),
        )
        return {"traffic": traffic, "ai": ai, "imports": manuals}


def main():
    from benchmark import BASE, project
    from cluster_eval import instances
    from integration import dependencies
    from local_provider import provider

    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--before", action="store_true")
    cli.add_argument(
        "--port",
        required=True,
        type=int,
        help="Trusted loopback Chat Completions endpoint",
    )
    cli.add_argument(
        "--tag", required=True, help="Short model identifier without credentials"
    )
    cli.add_argument("--seconds", type=int, choices=(30, 300, 600), default=300)
    cli.add_argument("--scale", choices=tuple(fixtures.SIZES), default="standard")
    cli.add_argument("--output", type=Path, required=True)
    args = cli.parse_args()
    if not 1024 <= args.port <= 65535 or not args.tag:
        cli.error("Expected a model name and a non-privileged loopback port")
    args.output.mkdir(parents=True, exist_ok=False)
    revision = (
        BASE
        if args.before
        else subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True
        ).strip()
    )
    with (
        project(args.before) as root,
        dependencies() as urls,
        tempfile.TemporaryDirectory(prefix="blend-desk-") as tmp,
        provider(tmp, port=args.port) as (tls, gate),
        instances(root, tmp, urls, tls) as (origins, password, _),
    ):
        target = make_url(urls["MYSQL_TEST_URL"])
        if target.host != "127.0.0.1" or target.database != "helpdesk_test":
            raise ValueError("Expected an isolated test database")
        env = {
            "PATH": os.environ["PATH"],
            "HOME": tmp,
            "DATABASE_URL": urls["MYSQL_TEST_URL"],
            "APP_ENV": "production",
            "PYTHON_DOTENV_DISABLED": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
        }
        db = create_engine(target, hide_parameters=True)

        def run(query):
            return statements(db, query)

        try:
            print("Seeding fresh local MySQL", args.scale, flush=True)
            bulk(root, db, env, args.scale)
            tokens = fixtures.login(origins[0], password)
            fixtures.verify_counts(run, origins[1], tokens)
            # Only the observer keeps waiting for late completions. API and
            # client deadlines and the request arrival schedule are unchanged.
            gate.reply_timeout = 180
            data = asyncio.run(exercise(origins, tokens, args.seconds))
            summary = verify_window(data, args.seconds)
            for origin in origins:
                fixtures.verify_counts(run, origin, tokens)
            until = time.monotonic() + gate.reply_timeout + 15
            while gate.snapshot()["active"] and time.monotonic() < until:
                time.sleep(0.2)
            meter = gate.snapshot()
            data["observations"] = gate.observations()
            if not meter["accepted"] or meter["active"] or meter["failed"]:
                diagnostic = {
                    "proxy": meter,
                    "usage": gate.usage(),
                    "observations": data["observations"],
                }
                (args.output / "incomplete.json").write_text(
                    json.dumps(diagnostic, indent=2) + "\n"
                )
                raise RuntimeError(
                    "Local model unavailable or still running. See incomplete.json"
                )
            truth = fixtures.audit_writes(run)
            if (
                truth["broken_links"]
                or truth["sources"] != truth["receipts"]
                or truth["tickets"] != truth["sources"]
            ):
                raise RuntimeError("Unexpected ticket or receipt state")
            summary.update(
                revision=revision,
                model=args.tag,
                mode="local-model",
                synthetic=True,
                harness=harness(),
                seconds=args.seconds,
                processes=2,
                rate=RATE,
                provider_limit=2,
                seed_tickets=fixtures.SIZES[args.scale][0],
                seed_manuals=fixtures.SIZES[args.scale][1],
                sql=truth,
                pending_drafts=int(
                    run("SELECT COUNT(*) FROM drafts WHERE status='editable'")
                ),
                proxy=meter,
                observer_timeout_s=gate.reply_timeout,
                model_usage=gate.usage(),
            )
            check_observations(summary, data["observations"])
        finally:
            db.dispose()
        for name, value in (("summary", summary), ("rows", data)):
            (args.output / (name + ".json")).write_text(
                json.dumps(value, indent=2, ensure_ascii=False) + "\n"
            )
        print(
            json.dumps({k: v for k, v in summary.items() if k != "traffic"}), flush=True
        )


if __name__ == "__main__":
    main()
