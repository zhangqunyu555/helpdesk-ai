"""Repeat or overlap manual saves on two API containers sharing disposable MySQL."""

import argparse
import asyncio
import hashlib
import json
import math
import re
from collections import Counter
from pathlib import Path
from time import perf_counter

import httpx

PRIOR = "85900c680d2006dd48bb90188a3c60d6d3d3430b"
ROUNDS = 12


def analyze(pairs, sql):
    def check(value):
        if not value:
            raise ValueError("Manual save, owner lookup or SQL audit mismatch")

    check(len(pairs) == 2 * ROUNDS and not sql["tickets"])
    writes = []
    retry_ms = []
    receipts = {}
    for i, pair in enumerate(pairs):
        key = f"manual-{i:02d}"
        repeat = i < ROUNDS
        check(
            pair["key"] == key and pair["phase"] == ("repeat" if repeat else "overlap")
        )
        check(pair["peer"] == 404)
        a, b = pair["posts"]
        if repeat:
            check(a["status"] == 201)
            retry_ms.append(b["ms"])
        for post in (a, b):
            check(math.isfinite(post["ms"]) and post["ms"] >= 0)
            check(re.fullmatch("[0-9a-f]{32}", post["id"]))
            if post["status"] == 201:
                writes.append(post["id"])
        if a["id"] == b["id"]:
            check(sorted([a["status"], b["status"]]) == [200, 201])
            check(pair["lookup"] == {"status": 200, "id": a["id"]})
            receipts[key] = a["id"]
        else:
            check(a["status"] == b["status"] == 201)
            check(pair["lookup"] == {"status": 404})
    check(len(set(writes)) == len(writes))
    check(sorted(writes) == sorted(sql["drafts"]) and receipts == sql["receipts"])
    return {
        "pairs": len(pairs),
        "unique": len(receipts),
        "created": len(writes),
        "drafts": len(sql["drafts"]),
        "receipts": len(sql["receipts"]),
        "tickets": sql["tickets"],
        "codes": dict(Counter(str(r["status"]) for p in pairs for r in p["posts"])),
        "repeat_second_p95_ms": sorted(retry_ms)[math.ceil(0.95 * ROUNDS) - 1],
    }


async def probe(urls, users):
    async with httpx.AsyncClient(trust_env=False, timeout=10) as client:

        async def login_user(name, password):
            login = await client.post(
                urls[0] + "/auth/login", json={"username": name, "password": password}
            )
            login.raise_for_status()
            return "Bearer " + login.json()["access_token"]

        owner, peer = [await login_user(*user) for user in users]

        async def save(url, headers, body):
            start = perf_counter()
            result = await client.post(url + "/drafts", headers=headers, json=body)
            duration = round((perf_counter() - start) * 1000, 3)
            result.raise_for_status()
            item = result.json()
            if item["version"] != 1 or not body.items() <= item.items():
                raise ValueError("Incorrect manual draft contents")
            return {"id": item["id"], "status": result.status_code, "ms": duration}

        pairs = []
        for i in range(ROUNDS * 2):
            key = f"manual-{i:02d}"
            body = {
                "title": f"设备 {i} 报修",
                "description": "会议室的视频输入无法切换。",
            }
            headers = {"Authorization": owner, "Idempotency-Key": key}

            if i < ROUNDS:
                # Capture both outcomes for the audit. Never send the previous
                # draft ID or use its content to decide whether to retry.
                posts = [await save(url, headers, body) for url in urls]
            else:
                posts = await asyncio.gather(
                    *(save(url, headers, body) for url in urls)
                )
            # This route is present in both versions.
            path = "/api/ai/receipt"
            found = await client.get(urls[1] + path, headers=headers)
            other = await client.get(
                urls[0] + path, headers={**headers, "Authorization": peer}
            )
            lookup = {"status": found.status_code}
            if found.status_code == 200:
                if found.json()["saved_version"] != 1:
                    raise ValueError("Unexpected saved version")
                lookup["id"] = found.json()["draft"]["id"]
            pairs.append(
                {
                    "key": key,
                    "phase": "repeat" if i < ROUNDS else "overlap",
                    "posts": posts,
                    "lookup": lookup,
                    "peer": other.status_code,
                }
            )
        return pairs


def main():
    from benchmark import ROOT, identity, project
    from benchmarks.fixtures import sql
    from resilience import create_user
    from stack_check import api_url, stack

    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--before", action="store_true")
    cli.add_argument("--output", type=Path, required=True)
    opts = cli.parse_args()
    opts.output.mkdir(parents=True, exist_ok=False)

    def save(name, value):
        (opts.output / f"{name}.json").write_text(json.dumps(value, indent=2) + "\n")

    with project(opts.before, revision=PRIOR) as root:
        manifest = identity(root, opts.before, revision=PRIOR)
        manifest.update(replicas=2, model="off", rounds=ROUNDS)
        for name in ("manual_replay.py", "resilience.py"):
            path = "scripts/" + name
            manifest["harness"][path] = hashlib.sha256(
                (ROOT / path).read_bytes()
            ).hexdigest()
        save("manifest", manifest)
        with stack(root, 2) as (compose, _):
            users = [
                (n, create_user(compose, n, "blue", "requester"))
                for n in ("owner", "peer")
            ]
            pairs = asyncio.run(probe([api_url(compose, i) for i in (1, 2)], users))
            raw = sql(
                compose,
                "SELECT `key`,draft_id FROM draft_receipts WHERE saved_version=1;",
            )
            observation = {
                "drafts": sql(compose, "SELECT id FROM drafts ORDER BY id;").split(),
                "receipts": dict(row.split() for row in raw.splitlines()),
                "tickets": int(sql(compose, "SELECT COUNT(*) FROM tickets;")),
            }
            if int(sql(compose, "SELECT COUNT(*) FROM draft_receipts;")) != len(
                observation["receipts"]
            ):
                raise ValueError("Unexpected number of receipts")
            save("rows", {"pairs": pairs, "sql": observation})
            summary = analyze(pairs, observation)
            save("summary", summary)
            print("Manual save audit", summary, flush=True)


if __name__ == "__main__":
    main()
