"""Isolate the original transactional queue-count change, with no competing queries."""

import argparse
import asyncio
import hashlib
import json
import math
import time
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from statistics import fmean

import httpx

REVISIONS = {
    "before": "bfc05b477df216d1ecfac5f13bc37821391b0b81",
    "after": "4405a0d2ab8bc7f050a6e18d867d89b18f9562f3",
}
ORDER = ("before", "after", "after", "before")
STEPS = ("draft", "confirm", "retry", "claim", "resolve", "history")
COUNTED = {"confirm", "claim", "resolve"}
WARM, TOTAL, BLOCK = 16, 256, 8


def require(ok):
    if not ok:
        raise ValueError("Counter cost trial differs from its plan or SQL audit")


def stats(xs):
    xs = sorted(xs)
    return {
        "n": len(xs),
        "mean_ms": round(fmean(xs), 3),
        "p50_ms": xs[math.ceil(0.50 * len(xs)) - 1],
        "p95_ms": xs[math.ceil(0.95 * len(xs)) - 1],
    }


def analyze(trials, scale, side):
    size = {"standard": 100_000, "large": 1_000_000}[scale]
    positions = [i for i, name in enumerate(ORDER, 1) if name == side]
    require([t["position"] for t in trials] == positions and len(positions) == 2)
    pooled = defaultdict(list)
    reports = []

    def check_step(row, route, user):
        require(
            row["ok"]
            and row["route"] == route
            and row["user"] == user
            and row["status"] == (201 if route in ("draft", "confirm") else 200)
            and row["inflight"] == 1
            and math.isfinite(row["ms"])
            and row["ms"] > 0
        )

    for trial in trials:
        tickets, views = trial["tickets"], trial["views"]
        require(len(tickets) == len({r["id"] for r in tickets}) == TOTAL)
        require(len(views) == TOTAL // BLOCK)
        sql = trial["sql"]
        require(
            all(
                sql[k] == TOTAL
                for k in ("tickets", "receipts", "sources", "confirmed", "resolved")
            )
        )
        require(
            sql["events"] == 3 * TOTAL
            and sql["broken_links"] == sql["incomplete_histories"] == 0
        )
        values = defaultdict(list)
        for i, ticket in enumerate(tickets):
            require(len(ticket["steps"]) == len(STEPS))
            counted, other = [], []
            for key, row in zip(STEPS, ticket["steps"], strict=True):
                staff = key in ("claim", "resolve")
                check_step(row, key, f"a{i % 8:02d}" if staff else f"r{i % 40:05d}")
                (counted if key in COUNTED else other).append(row["ms"])
                if i >= WARM:
                    values[key].append(row["ms"])
            ms = ticket["ms"]
            require(math.isfinite(ms) and ms + 0.001 >= sum(counted) + sum(other))
            if i >= WARM:
                values["flow"].append(ms)
                values["counted_steps"].append(round(sum(counted), 4))
                values["other_steps"].append(round(sum(other), 4))
        for j, view in enumerate(views):
            check_step(view["row"], "summary", f"a{j % 8:02d}")
            # Both seed sizes have 10% open, 10% in progress and 80% resolved.
            # Each block finishes four new tickets per team.
            require(
                view["counts"]
                == {
                    "open": size // 20,
                    "in_progress": size // 20,
                    "resolved": size * 2 // 5 + (j + 1) * BLOCK // 2,
                    "mine": size // 80,
                }
            )
            if j >= WARM // BLOCK:
                values["summary"].append(view["row"]["ms"])
        reports.append(
            {
                "position": trial["position"],
                "sql": sql,
                **{k: stats(v) for k, v in values.items()},
            }
        )
        for k, v in values.items():
            pooled[k].extend(v)
    return {"trials": reports, "pooled": {k: stats(v) for k, v in pooled.items()}}


async def collect(url, tokens):
    from benchmarks.load import Task, Traffic

    tickets, views = [], []
    async with httpx.AsyncClient(base_url=url, trust_env=False, timeout=20) as client:
        traffic = Traffic([client], tokens, time.perf_counter())
        for i in range(TOTAL):
            start = len(traffic.rows)
            await traffic.run(Task(0, "flow", i % 40, i % 8, i % 100, 0))
            tid, elapsed = traffic.flows[-1]
            tickets.append({"id": tid, "steps": traffic.rows[start:], "ms": elapsed})
            if (i + 1) % BLOCK == 0:
                counts = await traffic.request(
                    "summary",
                    f"a{i // BLOCK % 8:02d}",
                    "/api/tickets/summary",
                    lambda value: isinstance(value, dict),
                )
                views.append({"row": traffic.rows[-1], "counts": counts})
    return {"tickets": tickets, "views": views}


def main():
    from benchmark import identity, project
    from benchmarks.fixtures import SIZES, audit, login, seed, verify_summary
    from stack_check import api_url, stack

    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--scale", choices=SIZES, required=True)
    cli.add_argument(
        "--output",
        type=Path,
        required=True,
        help="Parent for two new counts-* directories",
    )
    opt = cli.parse_args()
    dirs = {s: opt.output / f"counts-{opt.scale}-{s}" for s in REVISIONS}
    if any(d.exists() for d in dirs.values()):
        cli.error("Use fresh output directories")
    trials = {s: [] for s in REVISIONS}
    for d in dirs.values():
        d.mkdir(parents=True)
    for position, side in enumerate(ORDER, 1):
        rev = REVISIONS[side]
        print("Starting isolated stack", position, side, rev[:7], flush=True)
        folder = dirs[side]
        with project(True, revision=rev) as root:
            spec = identity(root, True, revision=rev)
            spec["harness"]["scripts/counter_cost.py"] = hashlib.sha256(
                Path(__file__).read_bytes()
            ).hexdigest()
            spec.update(
                scale=opt.scale,
                replicas=1,
                model="off",
                flow_count=TOTAL,
                warm=WARM,
                block=BLOCK,
            )
            manifest = folder / "manifest.json"
            if manifest.exists():
                require(json.loads(manifest.read_bytes()) == spec)
            else:
                manifest.write_text(json.dumps(spec, indent=2) + "\n")
            with stack(root) as (compose, _):
                url = api_url(compose)
                tokens = login(url, seed(compose, opt.scale))
                verify_summary(compose, url, tokens)
                started = datetime.now(UTC).isoformat()
                run = asyncio.run(collect(url, tokens))
                verify_summary(compose, url, tokens)
                run.update(position=position, started=started, sql=audit(compose))
                trials[side].append(run)
                (folder / "rows.json").write_text(
                    json.dumps(trials[side], separators=(",", ":")) + "\n"
                )
                print("SQL", run["sql"], flush=True)
        if len(trials[side]) == 2:
            result = analyze(trials[side], opt.scale, side)
            (folder / "summary.json").write_text(json.dumps(result, indent=2) + "\n")
            print(side, result["pooled"], flush=True)


if __name__ == "__main__":
    main()
