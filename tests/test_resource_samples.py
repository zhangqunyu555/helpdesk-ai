import json

import pytest

from scripts.benchmarks.resources import (
    parse_stats,
    report,
    roles,
    sample_times,
    targets,
)


def docker_rows():
    return "\n".join(
        json.dumps(
            {
                "ID": str(index) * 64,
                "Name": f"deskcheck12ff00-{role}",
                "CPUPerc": "125.1%" if role == "db-1" else "0.0%",
                "MemUsage": ("1.5GiB" if role == "db-1" else "512KiB") + " / 8GiB",
                "PIDs": "23",
            }
        )
        for index, role in enumerate(roles(2, True), 1)
    )


def test_targets_are_scoped_and_stats_not_tied_to_private_ids():
    calls = []
    ids = [str(i) * 64 for i in range(1, 8)]

    def compose(*args):
        calls.append(args)
        return "\n".join(ids)

    assert targets(compose, 2, True) == ids
    assert calls == [("ps", "-q", "api", "worker", "db", "redis", "rabbit", "gateway")]
    assert set(roles(1, False)) == {"api-1", "worker-1", "db-1", "redis-1", "rabbit-1"}
    with pytest.raises(ValueError):
        targets(lambda *_args: "", 2, True)
    with pytest.raises(ValueError):
        targets(lambda *_args: "\n".join([*ids[:-1], "--all"]), 2, True)
    sample = parse_stats(docker_rows(), roles(2, True))
    assert sample["db-1"] == {"cpu_pct": 125.1, "mib": 1536, "pids": 23}
    assert sample["api-2"]["mib"] == 0.5
    assert "deskcheck" not in json.dumps(sample)


@pytest.mark.parametrize(
    "source,invalid",
    [
        ("api-2", "api-1"),
        ("worker-1", "web-1"),
        ("512KiB", "512"),
        ("125.1%", "nan%"),
        ("125.1%", "-7%"),
        ("512KiB", "nanMiB"),
    ],
)
def test_bad_docker_stats_are_not_silently_dropped(source, invalid):
    with pytest.raises(ValueError):
        parse_stats(docker_rows().replace(source, invalid), roles(2, True))


def test_every_scheduled_resource_sample_must_survive_replay():
    assert list(sample_times(60)) == [10, 40]
    assert len(sample_times(1800)) == 60
    expected = roles(2, True)
    samples = [
        {
            "target_s": at,
            "start_s": at + 0.01,
            "end_s": at + 2.0,
            "stats": parse_stats(docker_rows(), expected),
        }
        for at in sample_times(60)
    ]
    samples[1]["stats"]["db-1"]["mib"] = 1539.0
    samples[1]["stats"]["db-1"]["cpu_pct"] = 100.1
    windows = [{"resources": samples, "window_s": 60}]
    result = report(windows, expected)
    assert result["db-1"] == {
        "samples": 2,
        "median_cpu_pct": 112.6,
        "max_cpu_pct": 125.1,
        "max_mib": 1539,
        "first_mib": 1536,
        "last_mib": 1539,
        "max_pids": 23,
    }
    del samples[1]["stats"]["api-2"]
    with pytest.raises(ValueError):
        report(windows, expected)
    samples.pop()
    with pytest.raises(ValueError):
        report(windows, expected)


def test_mixed_model_driver_can_still_call_phase_without_monitor(monkeypatch):
    import asyncio
    from pathlib import Path

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    import benchmark

    async def traffic(*args):
        return {"planned": 0}

    async def monitor(*args):
        return [{"target_s": 10}]

    monkeypatch.setattr(benchmark, "measure", traffic)
    monkeypatch.setattr(benchmark.resources, "collect", monitor)
    assert asyncio.run(benchmark.phase([], {}, [], 30)) == {"planned": 0}
    assert "resources" not in asyncio.run(
        benchmark.phase([], {}, [], 0, ids=["x"], roles=["api-1"])
    )
    assert asyncio.run(benchmark.phase([], {}, [], 30, ids=["x"], roles=["api-1"])) == {
        "planned": 0,
        "resources": [{"target_s": 10}],
    }
