"""Paced helpdesk visits. Explicit synthetic assumptions, no production trace."""

import asyncio
import random
import time
from collections import Counter
from dataclasses import asdict, dataclass

import httpx

from .fixtures import SIZES
from .load import AGENTS, AttemptFailed, Task, Traffic, percentile, stats

SEED = 20261224


@dataclass(frozen=True)
class Visit:
    arrival: float
    name: str
    path: str
    owner: int
    agent: int
    old_id: int
    manual: int
    routes: list[str]
    wait_ms: list[int]


def plan(scale, count):
    if count not in (20, 200):
        raise ValueError("Expected 20 or 200 visitors")
    rng = random.Random(SEED)
    tickets, guides = SIZES[scale]
    jobs = []
    # Agent dashboards refresh every 20 seconds, staggered by one second.
    for i, name in enumerate(AGENTS):
        polls = [s * 1000 for s in range(4 + i, int(count * 1.5), 20)]
        jobs.append(
            Visit(
                0,
                name,
                "staff",
                i % 2,
                i,
                0,
                0,
                ["login", *(["agent_list", "summary"] * len(polls))],
                [0, *(t for due in polls for t in (due, due))],
            )
        )
    paths = ["follow", "follow", "lookup", "lookup", "report"] * (count // 5)
    rng.shuffle(paths)
    repeats = set(
        rng.sample(
            [i for i, p in enumerate(paths) if p == "report"],
            max(1, count // 25),
        )
    )
    ids = {
        team: [team, *rng.sample(range(team + 2, 2000, 2), count)] for team in (0, 1)
    }
    for i, path in enumerate(paths):
        team = int(i % 5 == 4)
        user = ids[team].pop(0)
        manual = team + 2 * (
            rng.randrange(10) if rng.random() < 0.7 else rng.randrange(10, guides // 2)
        )
        routes = ["login", "user_list"]
        waits = [0, 0, rng.randint(1500, 6000)]
        if path == "follow":
            routes += ["old_detail", "old_history"]
            waits.append(rng.randint(1500, 5000))
        else:
            routes.append("search")
            if path == "report":
                routes += ["draft", "confirm"]
                waits += [rng.randint(5000, 11000), rng.randint(3000, 6000)]
                if i in repeats:
                    routes.append("retry")
                    waits.append(rng.randint(500, 1200))
                routes += ["claim", "resolve", "history"]
                waits += [
                    rng.randint(2000, 4000),
                    rng.randint(7000, 16000),
                    rng.randint(3000, 8000),
                ]
        jobs.append(
            Visit(
                round(0.5 + i * 1.5 + rng.uniform(-0.3, 0.3), 3),
                f"r{user:05d}",
                path,
                user,
                team + 2 * rng.randrange(4),
                user + 2000 * rng.randrange(tickets // 2000),
                manual,
                routes,
                waits,
            )
        )
    return jobs


class VisitTraffic(Traffic):
    def __init__(self, clients, tokens, start, locks):
        super().__init__(clients, tokens, start)
        self.locks = locks

    async def request(self, kind, user, *args, **kwargs):
        # Each visitor uses relative reading times. Dashboard refreshes use
        # absolute deadlines, so a slow read cannot silently thin out the plan.
        wait = self.job.wait_ms[len(self.rows)] / 1000
        if self.job.path == "staff":
            wait = max(0, self.start + wait - time.perf_counter())
        if wait:
            await asyncio.sleep(wait)
        if user in self.locks:
            async with self.locks[user]:
                return await super().request(kind, user, *args, **kwargs)
        return await super().request(kind, user, *args, **kwargs)

    async def serve(self, job, password):
        self.job = job
        await asyncio.sleep(max(0, self.start + job.arrival - time.perf_counter()))
        name = job.name
        try:
            login = await self.request(
                "login",
                name,
                "/auth/login",
                lambda d: bool(d["access_token"]) and d["user"]["id"] == name,
                "POST",
                {"username": name, "password": password},
            )
        except AttemptFailed:
            return
        self.tokens[name] = login["access_token"]
        for kind in job.routes[1:]:
            action = "flow" if kind == "draft" else kind
            task = Task(0, action, job.owner, job.agent, job.manual, job.old_id)
            if action == "flow" and AGENTS[job.agent] not in self.tokens:
                return
            try:
                await self.run(task, requester=name, replay="retry" in job.routes)
            except AttemptFailed:
                if job.path != "staff":
                    return
            if action == "flow":
                return


async def exercise(base, password, scale, count):
    tokens = {}
    locks = {name: asyncio.Lock() for name in AGENTS}
    jobs = plan(scale, count)
    async with httpx.AsyncClient(
        base_url=base,
        trust_env=False,
        timeout=30,
        limits=httpx.Limits(
            max_connections=48, max_keepalive_connections=48, keepalive_expiry=2
        ),
    ) as client:
        start = time.perf_counter() + 0.1
        sessions = [VisitTraffic([client], tokens, start, locks) for _ in jobs]
        async with asyncio.TaskGroup() as group:
            for session, job in zip(sessions, jobs, strict=True):
                group.create_task(session.serve(job, password))
    return [{"plan": asdict(s.job), "rows": s.rows} for s in sessions], tokens


def analyze(sessions, scale, count):
    jobs = plan(scale, count)
    if [s["plan"] for s in sessions] != [asdict(j) for j in jobs]:
        raise ValueError("Missing or changed session")
    paths = {}
    for job, s in zip(jobs, sessions, strict=True):
        seq = s["rows"]
        if not seq or [r["route"] for r in seq] != job.routes[: len(seq)]:
            raise ValueError("Incomplete or out-of-order session trace")
        for row in seq:
            expected = (
                AGENTS[job.agent] if row["route"] in ("claim", "resolve") else job.name
            )
            if row["user"] != expected:
                raise ValueError("Unexpected visitor or staff identity")
        s_ms = sum(r["ms"] for r in seq)
        end_ms = (seq[-1]["at"] - seq[0]["at"]) * 1000 + seq[-1]["ms"]
        full = len(seq) == len(job.routes) and all(r["ok"] for r in seq)
        paths.setdefault(job.path, []).append((full, s_ms, end_ms))
    rows = [r for s in sessions for r in s["rows"]]
    planned = sum(len(j.routes) for j in jobs)
    return {
        "paths": {
            label: {
                "arrived": len(group),
                "completed": sum(ok for ok, _, _ in group),
                "successful_http_sum_p95_ms": percentile(
                    [ms for ok, ms, _ in group if ok], 95
                ),
                "successful_elapsed_p95_ms": percentile(
                    [ms for ok, _, ms in group if ok], 95
                ),
            }
            for label, group in paths.items()
        },
        "planned": planned,
        "not_sent": planned - len(rows),
        "sent": stats(rows),
        "by_route": {
            route: stats([r for r in rows if r["route"] == route])
            for route in sorted({route for job in jobs for route in job.routes})
        },
        "backend_counts": dict(
            Counter(str(r["backend"]) for r in rows if "backend" in r)
        ),
        "arrival_lag_p95_ms": percentile(
            [(s["rows"][0]["at"] - s["plan"]["arrival"]) * 1000 for s in sessions], 95
        ),
        "last_response_s": round(max(r["at"] + r["ms"] / 1000 for r in rows), 3),
    }
