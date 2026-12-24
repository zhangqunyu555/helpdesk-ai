from collections import Counter

import httpx
import pytest

from scripts.benchmarks.load import measure, mix, stats


def test_load_plan_keeps_the_same_queries_and_counts_omitted_work():
    plan = list(mix(40, 30))
    assert plan == list(mix(40, 30))
    assert Counter(task.kind for task in plan) == {
        "user_list": 240,
        "agent_list": 120,
        "summary": 120,
        "old_detail": 192,
        "old_history": 144,
        "search": 120,
        "drafts": 120,
        "flow": 24,
    }
    assert sum(t.steps for t in plan) == 1200
    assert all(t.at < 30 and t.owner % 2 == t.agent % 2 == t.manual % 2 for t in plan)
    with pytest.raises(ValueError):
        list(mix(10, 0))


def test_nearest_rank_never_erases_failed_attempts():
    rows = [
        {"ms": x, "status": 200 if x < 100 else 503, "ok": x < 100}
        for x in range(1, 101)
    ]
    result = stats(rows)
    assert (result["ok"], result["sent"]) == (99, 100)
    assert result["p95_ms"] == 95 and result["p99_ms"] == 99
    assert result["success_p95_ms"] == 95
    assert result["codes"] == {"200": 99, "503": 1}
    assert stats([])["p95_ms"] is None
    assert stats([rows[-1]])["success_p95_ms"] is None


def test_failed_first_write_stops_the_flow_without_counting_unsent_calls():
    import asyncio

    from scripts.benchmarks.load import Task

    keys = []

    async def run():
        async def failed(request):
            keys.append(request.headers.get("Idempotency-Key"))
            assert request.url.path == "/drafts"
            return httpx.Response(503, json={"detail": "do not log this private text"})

        async with httpx.AsyncClient(
            transport=httpx.MockTransport(failed), base_url="http://127.0.0.1"
        ) as client:
            return await measure(
                [client],
                {"r00000": "secret"},
                [Task(0, "flow", 0, 0, 0, 0)],
                duration=0,
            )

    data = asyncio.run(run())
    assert data["planned"] == 6 and data["overall"]["sent"] == 1
    assert data["not_sent"] == 5 and data["overall"]["ok"] == 0
    assert not data["completed_flows"] and data["capacity_skips"] == 0
    assert "secret" not in str(data) and "private text" not in str(data)
    assert keys[0] and data["rows"][0]["save_key"] == keys[0]


def test_server_latency_joins_only_known_request_ids_without_raw_logs():
    from scripts.benchmarks.load import join_timings

    rows = [
        {"request_id": "a", "status": 200, "ms": 10.0},
        {"request_id": "b", "status": 503, "ms": 1100.0},
        {"status": "error", "ms": 11},
        {"request_id": "d", "status": 200, "ms": 10.0},
    ]
    logs = """
    ignore service banners
    {"request_id":"a","status":200,"duration_ms":2.5,"sensitive":"nope"}
    {"request_id":"b","status":503,"duration_ms":1050}
    {"request_id":"c","status":500,"duration_ms":1200}
    {"request_id":"d","status":503,"duration_ms":4.5}
    """
    info = join_timings(rows, logs)
    assert info["paired"] == 2
    assert info["server_p95_ms"] == 1050
    assert info["outside_app_p95_ms"] == 50
    assert rows[0]["server_ms"] == 2.5
    assert "server_ms" not in rows[-1] and "sensitive" not in str(rows)


def test_comparison_pools_raw_samples_and_rejects_an_incomplete_run():
    from scripts.load_report import combine

    def window(ms, omitted):
        rows = [
            {
                "ms": v,
                "server_ms": v - 0.2,
                "route": "search",
                "status": 200,
                "ok": True,
            }
            for v in ms
        ]
        return {
            "rows": rows,
            "planned": len(rows) + omitted,
            "capacity_skips": omitted,
            "not_sent": omitted,
            "overall": stats(rows),
            "completed_flows": 0,
            "intended_flows": 0,
            "flows": [],
            "elapsed_s": 5,
            "window_s": 5,
            "peak_inflight": 3,
            "p95_start_lag_ms": 1,
        }

    left, right = window([1] * 30, 1), window([400, 2000], 0)
    merged = combine([left, right])
    assert merged["all"]["p95_ms"] == 400
    assert (
        merged["within_500ms"] == 31
        and merged["planned"] == 33
        and merged["capacity_skips"] == 1
    )
    left["rows"].pop()
    with pytest.raises(ValueError):
        combine([left, right])


def test_gateway_records_backend_replica_not_just_the_single_port():
    from scripts.benchmarks.load import join_timings

    rows = [
        {"request_id": "f1", "status": 200, "ms": 1.2},
        {"request_id": "f2", "status": 409, "ms": 0.9},
    ]
    logs = 'api-1  | {"request_id":"f1","status":200,"duration_ms":1.0}\napi-2  | {"request_id":"f2","status":409,"duration_ms":0.8}'
    assert join_timings(rows, logs)["paired"] == 2
    assert [r["backend"] for r in rows] == [1, 2]


def test_minute_stats_keep_empty_minutes_errors_and_late_requests():
    from scripts.load_report import per_minute

    windows = [
        {
            "window_s": 180,
            "rows": [
                {"at": 59.999, "ms": 800, "ok": False, "status": 503},
                {"at": 60, "ms": 12, "ok": True, "status": 200},
                {"at": 180.001, "ms": 14, "ok": True, "status": 201},
            ],
        }
    ]
    result = per_minute(windows)
    assert [(v["start_s"], v["sent"], v["ok"]) for v in result] == [
        (0, 1, 0),
        (60, 1, 1),
        (120, 0, 0),
        (180, 1, 1),
    ]
    assert result[0]["over_500ms"] == 1
    assert result[0]["max_ms"] == 800
    assert result[2]["max_ms"] is None
    assert result[-1]["p95_ms"] == 14
    assert per_minute([*windows, *windows])[-1]["round"] == 2
    assert not per_minute([{"window_s": 30, "rows": []}])


def test_high_rate_sweep_retains_time_and_request_bounds(monkeypatch):
    import sys
    from pathlib import Path

    monkeypatch.syspath_prepend(str(Path(__file__).parents[1] / "scripts"))
    from scripts import benchmark

    launched = []
    monkeypatch.setattr(benchmark, "run", launched.append)

    def invoke(*rates, seconds=30, repeat=3):
        monkeypatch.setattr(
            sys,
            "argv",
            [
                "benchmark.py",
                "--output",
                "example",
                "--seconds",
                str(seconds),
                "--repeat",
                str(repeat),
                "--rates",
                *map(str, rates),
            ],
        )
        benchmark.main()

    invoke(40, seconds=1800, repeat=1)
    invoke(400, 600, 800)
    assert [item.rates for item in launched] == [[40], [400, 600, 800]]
    for rates, seconds, repeat in (
        ([800], 60, 1),
        ([850], 30, 1),
        ([400, 600, 800], 30, 5),
        ([800, 800], 30, 1),
        ([0], 30, 1),
        ([799], 30, 1),
    ):
        with pytest.raises(SystemExit) as err:
            invoke(*rates, seconds=seconds, repeat=repeat)
        assert err.value.code == 2
    assert len(launched) == 2


def test_lost_save_is_visible_even_if_the_rest_of_the_flow_never_started():
    from scripts.benchmarks.load import check_saves

    attempts = [{"save_key": "ok", "ok": True}, {"save_key": "unknown", "ok": False}]
    audit = {
        "drafts": 2,
        "editable": 1,
        "links": [["ok", "first"], ["unknown", "second"]],
    }
    assert check_saves(attempts, audit, confirmed=1, legacy=False) == {
        "started": 2,
        "acknowledged": 1,
        "drafts": 2,
        "editable": 1,
        "receipts": 2,
        "saved_without_success": 1,
    }
    old = check_saves(attempts, {**audit, "links": None}, confirmed=1, legacy=True)
    assert old["saved_without_success"] == 1 and old["receipts"] is None
    for bad in (
        {"links": None},
        {"links": [["ok", "first"]]},
        {"links": [["ok", "first"], ["unknown", "first"]]},
        {"links": [["ok", "first"], ["ok", "second"]]},
        {"links": [["ok", "first"], ["foreign", "second"]]},
        {"drafts": 1, "editable": 0, "links": [["unknown", "second"]]},
        {"editable": 0},
    ):
        with pytest.raises(ValueError):
            check_saves(attempts, {**audit, **bad}, confirmed=1, legacy=False)


def test_single_connection_clients_are_exclusive_and_reusable_after_cancellation():
    import asyncio

    from scripts.benchmarks.load import SlotClients

    class Recorder:
        def __init__(self):
            self.busy = False

        async def request(self, method, name, *, release):
            assert method == "GET" and not self.busy
            self.busy = True
            try:
                await release.wait()
                return name
            finally:
                self.busy = False

    async def run():
        clients = [Recorder(), Recorder()]
        slots = SlotClients(clients)
        gate = asyncio.Event()
        first, second = [
            asyncio.create_task(slots.request("GET", name, release=gate))
            for name in ("a", "b")
        ]
        await asyncio.sleep(0)
        assert all(c.busy for c in clients)
        with pytest.raises(RuntimeError, match="slot"):
            await slots.request("GET", "overflow", release=gate)
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        gate.set()
        assert await slots.request("GET", "replacement", release=gate) == "replacement"
        assert await second == "b"
        assert all(not c.busy for c in clients)

    asyncio.run(run())
