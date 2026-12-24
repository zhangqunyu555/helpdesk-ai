"""Open-loop synthetic traffic. Keep rejected, failed and never-sent work distinct."""

import asyncio
import json
import math
import random
import re
import time
from collections import Counter
from dataclasses import dataclass
from uuid import uuid4

import httpx

BASE = "d6ca8018c43c60fb4c20bef03f0272a566659404"
CLIENTS = 48
REQUESTERS = [f"r{i:05d}" for i in range(40)]
AGENTS = [f"a{i:02d}" for i in range(8)]
MIX = (
    ["user_list"] * 10
    + ["agent_list"] * 5
    + ["summary"] * 5
    + ["old_detail"] * 8
    + ["old_history"] * 6
    + ["search"] * 5
    + ["drafts"] * 5
    + ["flow"]
)


@dataclass(frozen=True)
class Task:
    at: float
    kind: str
    owner: int
    agent: int
    manual: int
    old_id: int

    @property
    def steps(self):
        return 6 if self.kind == "flow" else 1


def mix(rate, seconds):
    if rate <= 0 or seconds <= 0 or (rate * seconds) % 50:
        raise ValueError("Use a positive window and a multiple of 50 requests")
    rng = random.Random(42)
    for j in range(rate * seconds // 50):
        block = MIX.copy()
        rng.shuffle(block)
        for i, kind in enumerate(block):
            owner = rng.randrange(40)
            # A larger library changes the search cost, never the query set.
            agent = rng.randrange(4) * 2 + owner % 2
            manual = rng.randrange(100) * 2 + owner % 2
            old_id = owner + 2000 * rng.randrange(50)
            yield Task(
                (j + i / len(block)) * 50 / rate, kind, owner, agent, manual, old_id
            )


def burst():
    return [Task(0, "search", i, i % 8, i, 0) for i in range(CLIENTS)]


def percentile(values, p):
    return (
        round(sorted(values)[math.ceil(len(values) * p / 100) - 1], 2)
        if values
        else None
    )


def stats(rows):
    times = [r["ms"] for r in rows]
    successes = [r["ms"] for r in rows if r["ok"]]
    return {
        "sent": len(rows),
        "ok": len(successes),
        "codes": dict(Counter(str(r["status"]) for r in rows)),
        "p50_ms": percentile(times, 50),
        "p95_ms": percentile(times, 95),
        "p99_ms": percentile(times, 99),
        "success_p95_ms": percentile(successes, 95),
        "over_500ms": sum(x > 500 for x in times),
    }


def join_timings(rows, logs):
    """Correlate sanitized timings after a window. Never store raw container logs."""
    clients = {row["request_id"]: row for row in rows if row.get("request_id")}
    for line in logs.splitlines():
        match = re.match(r"^\s*(?:\S+-)?api-(\d+)\s*\|\s*", line)
        if match:
            line = line[match.end() :]
        try:
            data = json.loads(line)
        except ValueError:
            continue
        if not isinstance(data, dict):
            continue
        request = clients.get(data.get("request_id"))
        duration = data.get("duration_ms")
        if (
            request
            and request["status"] == data.get("status")
            and isinstance(duration, (int, float))
            and duration >= 0
            and math.isfinite(duration)
        ):
            request["server_ms"] = duration
            for name in (
                "sql_calls",
                "sql_ms",
                "max_sql_ms",
                "before_auth_ms",
                "auth_end_ms",
            ):
                number = data.get(name)
                if (
                    type(number) in (int, float)
                    and math.isfinite(number)
                    and number >= 0
                ):
                    request[name] = number
            if match:
                request["backend"] = int(match[1])
    paired = [r for r in rows if "server_ms" in r]
    return {
        "paired": len(paired),
        "server_p95_ms": percentile([r["server_ms"] for r in paired], 95),
        "outside_app_p95_ms": percentile(
            [r["ms"] - r["server_ms"] for r in paired], 95
        ),
        "server_over_500ms": sum(r["server_ms"] > 500 for r in paired),
        "client_only_over_500ms": sum(
            r["ms"] > 500 and r["server_ms"] <= 500 for r in paired
        ),
    }


class AttemptFailed(Exception):
    """Stop dependent calls; an error record has already been written."""


class SlotClients:
    """Each in-flight call owns one HTTP client until its response is read."""

    def __init__(self, clients):
        self.free = list(clients)

    async def request(self, *args, **kwargs):
        # Traffic enforces the same cap before either client mode. Do not
        # queue excess work here: that would change the arrival process.
        if not self.free:
            raise RuntimeError("Request count exceeded available client slots")
        client = self.free.pop()
        try:
            return await client.request(*args, **kwargs)
        finally:
            self.free.append(client)


class Traffic:
    def __init__(self, clients, tokens, start):
        self.clients = clients
        self.tokens = tokens
        self.start = start
        self.rows = []
        self.flows = []
        self.busy = 0
        self.sent = 0

    async def request(
        self, kind, user, path, check, method="GET", body=None, expected=200, key=None
    ):
        headers = (
            {} if kind == "login" else {"Authorization": "Bearer " + self.tokens[user]}
        )
        if key:
            headers["Idempotency-Key"] = key
        node = self.sent % len(self.clients)
        self.sent += 1
        self.busy += 1
        start = time.perf_counter()
        row = {
            "route": kind,
            "user": user,
            "node": node,
            "at": round(start - self.start, 6),
            "inflight": self.busy,
            "status": "error",
            "ok": False,
        }
        if kind == "draft" and key:
            row["save_key"] = key
        try:
            res = await self.clients[node].request(
                method, path, json=body, headers=headers
            )
            row["ms"] = round((time.perf_counter() - start) * 1000, 4)
            row["status"] = res.status_code
            row["request_id"] = res.headers.get("X-Request-ID", "")
            if res.status_code != expected:
                if res.status_code in (429, 503):
                    for reason in [
                        "AI_QUEUE_FULL",
                        "AI_QUEUE_TIMEOUT",
                        "SEARCH_QUEUE_FULL",
                        "SEARCH_QUEUE_TIMEOUT",
                        "STORE_UNAVAILABLE",
                    ]:
                        if reason.encode() in res.content:
                            row["error"] = reason
                            break
                raise AttemptFailed
            data = res.json()
            if not check(data):
                row["error"] = "contract"
                raise AttemptFailed
            row["ok"] = True
            return data
        except (httpx.HTTPError, ValueError, KeyError, TypeError, IndexError) as exc:
            row["error"] = type(exc).__name__
            raise AttemptFailed from exc
        finally:
            row.setdefault("ms", round((time.perf_counter() - start) * 1000, 4))
            self.busy -= 1
            self.rows.append(row)

    async def run(self, task, *, requester=None, replay=True):
        kind = task.kind
        user = requester or (REQUESTERS + AGENTS)[task.owner]
        agent = AGENTS[task.agent]
        n = task.manual
        team = f"t{task.owner % 2}"
        old = f"old{task.old_id:08d}"
        call = self.request
        if kind == "user_list":
            await call(
                kind,
                user,
                "/api/tickets?limit=20",
                lambda d: (
                    len(d["items"]) == 20
                    and all(x["requester_id"] == user for x in d["items"])
                ),
            )
        elif kind == "agent_list":
            await call(
                kind,
                agent,
                "/api/tickets?status=open&limit=20",
                lambda d: (
                    len(d["items"]) == 20
                    and all(
                        x["team_id"] == team and x["status"] == "open"
                        for x in d["items"]
                    )
                ),
            )
        elif kind == "summary":
            await call(
                kind,
                agent,
                "/api/tickets/summary",
                lambda d: d["open"] >= 5000 and d["resolved"] >= 40000,
            )
        elif kind == "old_detail":
            await call(
                kind,
                user,
                "/tickets/" + old,
                lambda d: d["id"] == old and d["requester_id"] == user,
            )
        elif kind == "old_history":
            await call(
                kind,
                user,
                "/tickets/" + old + "/timeline",
                lambda d: (
                    d["ticket"]["id"] == old
                    and len(d["events"]) == d["ticket"]["version"]
                ),
            )
        elif kind == "drafts":
            await call(kind, user, "/api/drafts?limit=20", lambda d: "items" in d)
        elif kind == "search":
            await call(
                kind,
                user,
                "/api/manuals/search",
                lambda d: d["sources"][0]["id"] == f"guide{n:05d}",
                "POST",
                {"query": f"A{100 + n} E{1000 + n}"},
            )
        elif kind == "flow":
            start = time.perf_counter()
            draft = await call(
                "draft",
                user,
                "/drafts",
                lambda d: d["version"] == 1 and bool(d["id"]),
                "POST",
                {
                    "title": "网络不稳定",
                    "description": f"设备 A{100 + n} 重新连接时报告 E{1000 + n}，请协助排查。",
                },
                201,
                uuid4().hex,
            )
            path = "/drafts/" + draft["id"] + "/confirm"
            key = "retry-" + draft["id"]
            ticket = await call(
                "confirm",
                user,
                path,
                lambda d: d["version"] == 1 and d["status"] == "open",
                "POST",
                {"expected_version": 1},
                201,
                key,
            )
            tid = ticket["id"]
            if replay:
                await call(
                    "retry",
                    user,
                    path,
                    lambda d: d["id"] == tid,
                    "POST",
                    {"expected_version": 1},
                    key=key,
                )
            url = "/tickets/" + tid
            await call(
                "claim",
                agent,
                url,
                lambda d: d["assignee_id"] == agent and d["version"] == 2,
                "PATCH",
                {"expected_version": 1, "status": "in_progress"},
            )
            await call(
                "resolve",
                agent,
                url,
                lambda d: d["version"] == 3 and d["status"] == "resolved",
                "PATCH",
                {
                    "expected_version": 2,
                    "status": "resolved",
                    "note": "端口恢复后已复测。",
                },
            )
            await call(
                "history",
                user,
                url + "/timeline",
                lambda d: (
                    [e["kind"] for e in d["events"]]
                    == ["created", "claimed", "resolved"]
                ),
            )
            self.flows.append((tid, round((time.perf_counter() - start) * 1000, 3)))
        else:
            raise ValueError(kind)


async def measure(clients, tokens, tasks, duration):
    tasks = list(tasks)
    start = time.perf_counter() + 0.1
    traffic = Traffic(clients, tokens, start)
    lag = []
    omitted = Counter()

    async def schedule(task):
        await asyncio.sleep(max(0, start + task.at - time.perf_counter()))
        lag.append((time.perf_counter() - start - task.at) * 1000)
        if traffic.busy >= CLIENTS:
            omitted[task.kind] += task.steps
            return
        try:
            await traffic.run(task)
        except AttemptFailed:
            pass

    # Bound the number of sleeping coroutines even during a 30-minute soak.
    async with asyncio.TaskGroup() as group:
        for task in tasks:
            lead = start + task.at - time.perf_counter()
            if lead > 1:
                await asyncio.sleep(lead - 0.5)
            group.create_task(schedule(task))
    elapsed = max(time.perf_counter() - start, duration)
    await asyncio.sleep(max(0, start + duration - time.perf_counter()))
    rows = traffic.rows
    plan = sum(task.steps for task in tasks)
    return {
        "planned": plan,
        "window_s": duration,
        "elapsed_s": round(elapsed, 4),
        "sent_per_s": round(len(rows) / elapsed, 2),
        "users": len({r["user"] for r in rows}),
        "peak_inflight": max((r["inflight"] for r in rows), default=0),
        "p95_start_lag_ms": percentile(lag, 95),
        "p99_start_lag_ms": percentile(lag, 99),
        "max_start_lag_ms": percentile(lag, 100),
        "capacity_skips": sum(omitted.values()),
        "not_sent": plan - len(rows),
        "overall": stats(rows),
        "completed_flows": len(traffic.flows),
        "intended_flows": sum(t.kind == "flow" for t in tasks),
        "flow_p95_ms": percentile([r[1] for r in traffic.flows], 95),
        "by_route": {
            k: stats([r for r in rows if r["route"] == k])
            for k in sorted({r["route"] for r in rows})
        },
        "rows": rows,
        "flows": traffic.flows,
        "skipped_by_route": dict(omitted),
    }


def check_saves(attempts, snapshot, *, confirmed, legacy):
    """Count drafts even when a lost POST prevented confirmation and all later steps."""
    keys = {row["save_key"] for row in attempts}
    seen = {row["save_key"] for row in attempts if row["ok"]}
    total, editable = snapshot["drafts"], snapshot["editable"]
    links = snapshot["links"]
    if not (
        len(keys) == len(attempts)
        and len(seen) <= total <= len(keys)
        and 0 <= confirmed <= total == confirmed + editable
        and legacy == (links is None)
    ):
        raise ValueError("Manual draft totals do not match")
    if links is not None:
        recorded = {key for key, _ in links}
        if not (
            len(links) == total == len(recorded) == len({did for _, did in links})
            and seen <= recorded <= keys
        ):
            raise ValueError("Manual receipt missing or reused")
    return {
        "started": len(keys),
        "acknowledged": len(seen),
        "drafts": total,
        "editable": editable,
        "receipts": len(links) if links is not None else None,
        "saved_without_success": total - len(seen),
    }
