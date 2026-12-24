"""Repeat one keyed AI draft in two processes, first sequentially then concurrently."""

import argparse
import asyncio
import hashlib
import json
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx
from sqlalchemy import inspect, text

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.benchmarks.load import stats

BEFORE = "7ff8ca2b918547ecc4b0b9993ce482514aad2210"
AFTER = "5e5f9547a633f3f0e9e4b9428eb64e133780f59a"
MODES = ("repeat", "overlap")


def summarize(episodes):
    if [(e["path"], e["user"]) for e in episodes] != [
        (mode, i) for mode in MODES for i in range(8)
    ]:
        raise ValueError("Missing or changed replay episode")
    results = {}
    for mode in MODES:
        selected = [e for e in episodes if e["path"] == mode]
        duplicates = complete = recovered = busy = 0
        latencies = []
        for e in selected:
            a, b = e["requests"]
            ids = {r["draft_id"] for r in (a, b) if r["draft_id"]}
            duplicates += len(ids) > 1
            found = e["receipt"]
            readback = (
                found["status"] == 200
                and found["version"] == 1
                and ids == {found["draft_id"]}
            )
            good = True
            for r in (a, b):
                waiting = (
                    r["status"] == 409
                    and r.get("reason") == "GENERATION_IN_PROGRESS"
                    and r.get("wait") == "1"
                )
                busy += waiting
                success = r["status"] == 200 and bool(r["draft_id"]) and r["facts"]
                recovered += success and r["saved_version"] == 1
                good &= success or (waiting and readback)
                latencies.append({"ms": r["ms"], "status": r["status"], "ok": success})
            complete += good and len(ids) == 1
        results[mode] = {
            "pairs": len(selected),
            "complete": complete,
            "duplicates": duplicates,
            "busy": busy,
            "recovered": recovered,
            "accepted": sum(e["accepted"] for e in selected),
            "http": stats(latencies),
            "readable": sum(e["receipt"]["status"] == 200 for e in selected),
        }
    return results


async def exercise(origins, password, service):
    from cluster_eval import USERS, login

    assert len(USERS) == 8
    rows = []
    service.delay = 0.45
    async with (
        httpx.AsyncClient(base_url=origins[0], trust_env=False, timeout=60) as left,
        httpx.AsyncClient(base_url=origins[1], trust_env=False, timeout=60) as right,
    ):
        identities = [await login(left, name, password) for name in USERS]

        async def send(api, headers, number):
            start = time.perf_counter()
            response = await api.post(
                "/ai/draft",
                headers=headers,
                json={
                    "message": f"实验室的 X33 频繁断网，请生成报修草稿。观察编号 {number}。"
                },
            )
            ms = round(1000 * (time.perf_counter() - start), 3)
            data = response.json()
            draft = data.get("draft") or {}
            return {
                "status": response.status_code,
                "reason": data.get("detail"),
                "wait": response.headers.get("retry-after"),
                "ms": ms,
                "saved_version": data.get("saved_version"),
                "draft_id": draft.get("id"),
                "facts": all(
                    s in draft.get("description", "")
                    for s in ("实验室", "X33", "频繁断网", str(number))
                ),
            }

        for j, mode in enumerate(MODES):
            for i, identity in enumerate(identities):
                number = 10 * (j + 1) + i
                headers = identity | {"Idempotency-Key": f"observation-{number}"}
                before = service.snapshot()["accepted"]
                if mode == "repeat":
                    # The second request only knows the operation key and original
                    # message. Never feed it the draft ID from the first response.
                    calls = [
                        await send(left, headers, number),
                        await send(right, headers, number),
                    ]
                else:
                    calls = await asyncio.gather(
                        send(left, headers, number), send(right, headers, number)
                    )
                stored = await right.get("/api/ai/receipt", headers=headers)
                result = stored.json()
                receipt = {
                    "status": stored.status_code,
                    "draft_id": (result.get("draft") or {}).get("id"),
                    "version": result.get("saved_version"),
                }
                delta = service.snapshot()["accepted"] - before
                rows.append(
                    {
                        "path": mode,
                        "user": i,
                        "requests": calls,
                        "receipt": receipt,
                        "accepted": delta,
                    }
                )
                print(
                    mode,
                    i,
                    [r["status"] for r in calls],
                    "model calls",
                    delta,
                    flush=True,
                )
    return rows


def validate(rows, summary):
    result = summarize(rows)
    if summary["groups"] != result:
        raise ValueError("Reported replay result differs from the raw episodes")
    sql = summary["sql"]
    drafts = {r["draft_id"] for e in rows for r in e["requests"] if r.get("draft_id")}
    if (
        sql["tickets"]
        or sql["drafts"] != len(drafts)
        or sql["receipts"] not in (None, len(drafts))
    ):
        raise ValueError("Unexpected draft, receipt or ticket count")
    meter = summary["proxy"]
    if (
        meter["failed"]
        or meter["active"]
        or meter["limited"]
        or meter["accepted"] != sum(r["accepted"] for r in rows)
        or not meter["accepted"]
    ):
        raise ValueError("Unaccounted model activity")
    if summary["mode"] == "local-model":
        usage = summary["usage"]
        if usage["reported"] + usage["unreported"] != meter["accepted"]:
            raise ValueError("Wrong model usage count")


def main():
    from benchmark import project
    from cluster_eval import instances, pinned_apps
    from integration import dependencies
    from local_provider import provider

    cli = argparse.ArgumentParser(description=__doc__)
    pinned_apps(cli, BEFORE, AFTER)
    cli.add_argument("--port", type=int, help="Optional trusted local model port")
    cli.add_argument("--tag", help="Short model identifier without credentials")
    cli.add_argument("--output", type=Path, required=True)
    args = cli.parse_args()
    if args.port is not None and (not args.tag or not 1024 <= args.port <= 65535):
        cli.error("Expected a loopback model port above 1023 and a model tag")
    args.output.mkdir(exist_ok=False, parents=True)
    with (
        project(bool(args.revision), revision=args.revision) as source,
        dependencies() as urls,
        tempfile.TemporaryDirectory(prefix="desk-replay-") as tmp,
        provider(tmp, port=args.port) as (tls, service),
        instances(source, tmp, urls, tls) as (origins, password, db),
    ):
        rows = asyncio.run(exercise(origins, password, service))
        with db.connect() as conn:
            sql = {
                "drafts": conn.scalar(text("SELECT COUNT(*) FROM drafts")),
                "tickets": conn.scalar(text("SELECT COUNT(*) FROM tickets")),
                "receipts": conn.scalar(text("SELECT COUNT(*) FROM draft_receipts"))
                if inspect(conn).has_table("draft_receipts")
                else None,
            }
        summary = {
            "sql": sql,
            "groups": summarize(rows),
            "mode": "local-model" if args.port else "scripted",
            "synthetic": True,
            "processes": 2,
            "provider_limit": 2,
            "model": args.tag if args.port else None,
            "usage": service.usage() if args.port else None,
            "proxy": service.snapshot(),
            "harness": {
                name: hashlib.sha256((ROOT / "scripts" / name).read_bytes()).hexdigest()
                for name in (
                    "draft_replay.py",
                    "cluster_eval.py",
                    "local_provider.py",
                    "integration.py",
                    "benchmark.py",
                )
            },
            "revision": args.revision
            or subprocess.check_output(
                ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True
            ).strip(),
        }
        validate(rows, summary)
    for name, value in (("rows", rows), ("summary", summary)):
        (args.output / (name + ".json")).write_text(
            json.dumps(value, indent=2, ensure_ascii=False) + "\n"
        )
    print("SQL", sql, "provider", summary["proxy"])


if __name__ == "__main__":
    main()
