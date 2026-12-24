"""Run paired opt-in controls against two API processes and a local model."""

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
from sqlalchemy import text

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.benchmarks.load import percentile
from scripts.benchmarks.scenarios import PRODUCTS


def order(i):
    # Swap which variant goes first on successive devices, including cache effects.
    turns = ["resume", "plain"]
    profiles = ["unselected", "profile"]
    if i % 2:
        turns.reverse()
        profiles.reverse()
    return ["first", *turns, "retype", *profiles, "revoked"]


def report(rows):
    if not 0 < len(rows) <= len(PRODUCTS):
        raise ValueError("Empty or oversized cohort")
    groups = {key: [] for key in order(0)}
    for i, episode in enumerate(rows):
        product = PRODUCTS[i]
        actions = episode["actions"]
        if episode["device"] != product.device or [
            r["action"] for r in actions
        ] != order(i):
            raise ValueError("Missing or reordered device or action")
        for row in actions:
            key = row["action"]
            skipped = row.get("skipped", False)
            if skipped != (key == "resume" and not episode["saved"]):
                raise ValueError("Invalid continuation skip")
            if skipped:
                continue
            area = (
                product.site
                if key not in ("profile", "unselected", "revoked")
                else f"B{i + 100}"
            )
            facts = (product.device, area, product.symptom)
            desc = (row["draft"] or {}).get("description", "")
            if key in ("plain", "unselected", "revoked") and (
                row["device_in_prompt"]
                or row["area_in_prompt"]
                or product.device in desc
                or f"B{i + 100}" in desc
            ):
                raise ValueError("Unselected identifier found in model input or draft")
            if row["draft"] and row["status"] != 200:
                raise ValueError("Unexpected draft with failure")
            if key == "revoked" and (row["calls"] or row["tokens"]):
                raise ValueError("Stale profile reached the provider")
            groups[key].append(dict(row, complete=all(x in desc for x in facts)))
    return {
        name: {
            "planned": len(rows),
            "sent": len(group),
            "asked": sum(r["asked"] for r in group),
            "drafts": sum(bool(r["draft"]) for r in group),
            "complete": sum(r["complete"] for r in group),
            "errors": sum(r["status"] != 200 for r in group),
            "refused_without_call": sum(
                r["status"] == 409 and r["error"] == "MEMORY_CHANGED" and not r["calls"]
                for r in group
            ),
            "device_in_prompt": sum(r["device_in_prompt"] for r in group),
            "area_in_prompt": sum(r["area_in_prompt"] for r in group),
            "calls": sum(r["calls"] for r in group),
            "tokens": sum(r["tokens"] for r in group),
            "p95_ms": percentile([r["ms"] for r in group], 95),
        }
        for name, group in groups.items()
    }


def audit(rows, summary):
    groups = report(rows)
    if summary["cases"] != len(rows) or groups != summary["groups"]:
        raise ValueError("Incomplete continuation report")
    count = sum(g["drafts"] for g in groups.values())
    ids = {r["draft"]["id"] for e in rows for r in e["actions"] if r.get("draft")}
    if len(ids) != count or summary["sql"] != {
        "drafts": count,
        "receipts": count,
        "tickets": 0,
        "live": 0,
    }:
        raise ValueError("Unexpected SQL state after clearing both slots")
    proxy, usage = summary["proxy"], summary["usage"]
    if (
        proxy["active"]
        or proxy["failed"]
        or proxy["limited"]
        or usage["unreported"]
        or not proxy["accepted"]
        or proxy["accepted"] != usage["reported"]
        or usage["reported"] != sum(g["calls"] for g in groups.values())
        or usage["input"] + usage["output"] != sum(g["tokens"] for g in groups.values())
    ):
        raise ValueError("Unreconciled model traffic")


async def exercise(origins, password, service, count):
    from cluster_eval import USERS, login

    # Only one request at a time. Observe the two synthetic identifiers at the
    # provider boundary without storing prompts, authorization headers or payloads.
    seen = set()
    infer = service.infer

    def observe(payload):
        rendered = json.dumps(json.loads(payload)["messages"], ensure_ascii=False)
        seen.update(part for part in (product.device, area) if part in rendered)
        return infer(payload)

    service.infer = observe
    rows = []
    async with (
        httpx.AsyncClient(base_url=origins[0], trust_env=False, timeout=75) as left,
        httpx.AsyncClient(base_url=origins[1], trust_env=False, timeout=75) as right,
    ):
        people = [await login(left, name, password) for name in USERS]

        async def state():
            return (
                (await right.get("/api/memory", headers=auth)).raise_for_status().json()
            )

        async def clear(kind, revision):
            response = await left.delete(
                "/api/memory/" + kind,
                headers=auth,
                params={"expected_revision": revision},
            )
            response.raise_for_status()

        async def ask(key, message, choice):
            server, other = (left, right) if key == "first" else (right, left)
            headers = auth | {"Idempotency-Key": f"trial-{i}-{key}"}
            data = {"message": message}
            if choice:
                data["memory"] = choice
            seen.clear()
            before = service.usage()
            start = time.perf_counter()
            response = await server.post("/ai/draft", headers=headers, json=data)
            ms = round(1000 * (time.perf_counter() - start), 3)
            # Do not charge late provider work to the next user's experiment.
            for _ in range(600):
                if not service.snapshot()["active"]:
                    break
                await asyncio.sleep(0.1)
            else:
                raise TimeoutError("Model did not drain")
            after = service.usage()
            output = response.json()
            draft = output.get("draft")
            if draft:
                stored = await other.get("/api/ai/receipt", headers=headers)
                actual = stored.raise_for_status().json()["draft"]
                if any(
                    actual[k] != draft[k]
                    for k in ("id", "version", "title", "description")
                ):
                    raise ValueError("Cross-process draft readback failed")
                draft = {k: draft[k] for k in ("id", "title", "description")}
            return {
                "action": key,
                "status": response.status_code,
                "error": output.get("detail"),
                "draft": draft,
                "asked": bool(output.get("blocking_issues")) and not draft,
                "device_in_prompt": product.device in seen,
                "area_in_prompt": area in seen,
                "ms": ms,
                "calls": after["reported"] - before["reported"],
                "tokens": sum(after[k] - before[k] for k in ("input", "output")),
            }

        for i, product in enumerate(PRODUCTS[:count]):
            auth = people[i % len(people)]
            area = f"B{i + 100}"
            first = f"需要报修，设备是{product.device}。地点还没确定。"
            follow = f"地点已确认，在{product.site}，{product.symptom}。请生成草稿。"
            problem = f"{product.symptom}。请帮忙写报修草稿。"
            profile = None
            actions = []
            initial = await state()
            if any(initial[k]["value"] for k in ("profile", "context")):
                raise ValueError("Missing clean start")
            for key in order(i):
                if key == "first":
                    action = await ask(
                        key, first, {"keep_revision": initial["context"]["revision"]}
                    )
                    context = (await state())["context"]
                    saved = context["value"] == [first]
                elif key == "resume":
                    action = (
                        await ask(key, follow, {"resume_revision": context["revision"]})
                        if saved
                        else {"action": key, "skipped": True}
                    )
                elif key == "plain":
                    action = await ask(key, follow, None)
                elif key == "retype":
                    action = await ask(key, f"设备是{product.device}。" + follow, None)
                    pending = (await state())["context"]
                    if pending["value"]:
                        await clear("context", pending["revision"])
                else:
                    if profile is None:
                        write = await left.put(
                            "/api/memory/profile",
                            headers=auth,
                            json={
                                "consent": True,
                                "days": 7,
                                "expected_revision": initial["profile"]["revision"],
                                "device": product.device,
                                "area": area,
                            },
                        )
                        profile = write.raise_for_status().json()["revision"]
                    if key == "revoked":
                        await clear("profile", profile)
                    action = await ask(
                        key,
                        problem,
                        None if key == "unselected" else {"profile_revision": profile},
                    )
                actions.append(action)
            rows.append({"device": product.device, "saved": saved, "actions": actions})
            print(
                i + 1,
                count,
                product.device,
                [r.get("status") for r in actions],
                flush=True,
            )
    return rows


def main():
    from cluster_eval import instances
    from integration import dependencies
    from local_provider import provider

    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--port", type=int, required=True)
    cli.add_argument(
        "--tag", required=True, help="Model ID only. Do not include credentials."
    )
    cli.add_argument(
        "--count", type=int, default=len(PRODUCTS), choices=range(1, len(PRODUCTS) + 1)
    )
    cli.add_argument("--output", type=Path, required=True)
    args = cli.parse_args()
    args.output.mkdir(exist_ok=False, parents=True)
    with (
        dependencies() as urls,
        tempfile.TemporaryDirectory(prefix="desk-turns-") as tmp,
        provider(tmp, port=args.port) as (tls, service),
        instances(ROOT, tmp, urls, tls) as (origins, password, db),
    ):
        rows = asyncio.run(exercise(origins, password, service, args.count))
        with db.connect() as conn:
            sql = dict(
                conn.execute(
                    text("""
                SELECT (SELECT COUNT(*) FROM drafts) AS drafts,
                       (SELECT COUNT(*) FROM draft_receipts) AS receipts,
                       (SELECT COUNT(*) FROM tickets) AS tickets,
                       (SELECT COUNT(*) FROM memory_slots WHERE payload IS NOT NULL) AS live
            """)
                )
                .mappings()
                .one()
            )
        summary = {
            "synthetic": True,
            "processes": 2,
            "mode": "local-model",
            "model": args.tag,
            "cases": args.count,
            "sql": sql,
            "proxy": service.snapshot(),
            "usage": service.usage(),
            "harness": {
                name: hashlib.sha256((ROOT / "scripts" / name).read_bytes()).hexdigest()
                for name in (
                    "continuation.py",
                    "cluster_eval.py",
                    "local_provider.py",
                    "integration.py",
                    "benchmarks/scenarios.py",
                )
            },
            "revision": subprocess.check_output(
                ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True
            ).strip(),
        }

    def save(name, content):
        (args.output / (name + ".json")).write_text(
            json.dumps(content, indent=2, ensure_ascii=False) + "\n"
        )

    save("rows", rows)
    summary["groups"] = report(rows)
    save("summary", summary)
    audit(rows, summary)
    print(sql, summary["usage"])


if __name__ == "__main__":
    main()
