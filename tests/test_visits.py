"""Arrival plans, checks, and evidence for a less concentrated service desk workload."""

import asyncio
import time
from collections import Counter
from dataclasses import asdict

import httpx
import pytest

from scripts.benchmarks.visits import VisitTraffic, analyze, plan


def test_shift_uses_distinct_real_logins_and_both_popular_and_cold_documents():
    scheduled = plan("large", 200)
    assert scheduled == plan("large", 200)
    assert Counter(e.path for e in scheduled) == {
        "follow": 80,
        "lookup": 80,
        "report": 40,
        "staff": 8,
    }
    assert len({e.name for e in scheduled}) == 208
    assert {"r00000", "r00001", "a00", "a01"} <= {e.name for e in scheduled}
    visitors = [e for e in scheduled if e.path != "staff"]
    assert sum(e.owner % 2 == 0 for e in visitors) == 160
    assert all(e.owner % 2 == e.manual % 2 == e.agent % 2 for e in visitors)
    assert all(e.old_id % 2000 == e.owner and e.old_id < 1_000_000 for e in visitors)
    assert max(e.old_id for e in visitors) > 900_000
    docs = [e.manual for e in visitors if "search" in e.routes]
    assert max(docs) > 9000 and sum(i < 20 for i in docs) > 60
    assert sum("retry" in e.routes for e in visitors) == 8
    assert all(len(e.routes) == len(e.wait_ms) for e in visitors)
    assert (
        max(
            sum(start <= e.arrival < start + 60 for e in scheduled)
            for start in range(300)
        )
        <= 60
    )
    assert sum(len(e.routes) for e in scheduled) == 1136


def test_actual_login_body_is_never_written_into_the_session_record(monkeypatch):
    steps = []

    def response(req):
        steps.append(req.url.path)
        if req.url.path == "/auth/login":
            assert not req.headers.get("authorization")
            return httpx.Response(
                200, json={"access_token": "sensitive", "user": {"id": job.name}}
            )
        assert req.headers.get("authorization") == "Bearer sensitive"
        if req.url.path == "/api/tickets":
            return httpx.Response(
                200, json={"items": [{"requester_id": job.name}] * 20}
            )
        return httpx.Response(200, json={"sources": [{"id": f"guide{job.manual:05d}"}]})

    async def instant(delay):
        pass

    monkeypatch.setattr(asyncio, "sleep", instant)
    job = next(e for e in plan("standard", 20) if e.path == "lookup")

    async def exercise():
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(response), base_url="http://desk"
        ) as client:
            runner = VisitTraffic([client], {}, time.perf_counter(), {})
            await runner.serve(job, "one-time")
            assert steps == ["/auth/login", "/api/tickets", "/api/manuals/search"]
            assert all(r["ok"] for r in runner.rows)
            assert "sensitive" not in repr(runner.rows) and "one-time" not in repr(
                runner.rows
            )

    asyncio.run(exercise())


def test_failed_visits_are_kept_and_unissued_steps_are_not_http_errors():
    scheduled = plan("standard", 20)
    sessions = [
        {
            "plan": asdict(e),
            "rows": [
                {
                    "route": "login",
                    "user": e.name,
                    "status": 429,
                    "ok": False,
                    "ms": 5,
                    "at": e.arrival,
                }
            ],
        }
        for e in scheduled
    ]
    report = analyze(sessions, "standard", 20)
    assert report["sent"]["sent"] == 28
    assert report["sent"]["ok"] == 0
    assert report["not_sent"] == report["planned"] - 28
    assert all(v["completed"] == 0 for v in report["paths"].values())
    sessions[-1]["rows"][0]["route"] = "summary"
    with pytest.raises(ValueError):
        analyze(sessions, "standard", 20)
    with pytest.raises(ValueError):
        analyze(sessions[:-1], "standard", 20)


def test_visit_comparison_excludes_only_the_application_and_start_time():
    from scripts.recheck_evidence import validate_pairs

    a = {
        "application_files": {"main.py": "before"},
        "started": "first",
        "revision": "v1",
        "visitors": 200,
        "harness": {"auth": "1"},
    }
    b = dict(a, application_files={"main.py": "after"}, started="later", revision="v2")
    left = {"visits-before": {"manifest": a}}

    def both(right):
        return {**left, "visits-after": {"manifest": right}}

    validate_pairs(both(b))
    for item in (
        left,
        both(dict(b, visitors=20)),
        both(dict(b, harness={"auth": "2"})),
    ):
        with pytest.raises(ValueError):
            validate_pairs(item)
