"""Sample only the containers created for a timed local benchmark."""

import asyncio
import json
import math
import re
import statistics
import subprocess
import time

SERVICES = ("api", "worker", "db", "redis", "rabbit")
UNITS = {"B": 1 / 2**20, "KiB": 1 / 1024, "MiB": 1, "GiB": 1024, "TiB": 1024**2}


def roles(replicas, gateway):
    return [
        *(f"api-{i + 1}" for i in range(replicas)),
        *(service + "-1" for service in SERVICES[1:]),
        *(["gateway-1"] if gateway else []),
    ]


def targets(compose, replicas, gateway):
    # Empty docker stats arguments select every process in the Docker context.
    ids = compose("ps", "-q", *SERVICES, *(["gateway"] if gateway else [])).split()
    if (
        len(ids) != len(roles(replicas, gateway))
        or len(set(ids)) != len(ids)
        or any(not re.fullmatch(r"[a-f0-9]{64}", item) for item in ids)
    ):
        raise ValueError("Expected one running container per benchmark role")
    return ids


def parse_stats(output, expected):
    result = {}
    for line in output.splitlines():
        item = json.loads(line)
        role = item["Name"].partition("-")[2]
        memory = item["MemUsage"].partition("/")[0].strip()
        match = re.fullmatch(r"(\d+(?:\.\d+)?)\s*([KMGT]iB|B)", memory)
        if (
            role not in expected
            or role in result
            or not match
            or not re.fullmatch(r"\d+(?:\.\d+)?%", item["CPUPerc"])
        ):
            raise ValueError("Unexpected resource sample")
        result[role] = {
            "cpu_pct": float(item["CPUPerc"][:-1]),
            "mib": round(float(match[1]) * UNITS[match[2]], 3),
            "pids": int(item["PIDs"]),
        }
    if set(result) != set(expected):
        raise ValueError("Missing container")
    return result


def sample_times(duration):
    return range(10, duration - 4, 30)


async def collect(ids, expected, seconds):
    start = time.perf_counter()
    samples = []
    for target in sample_times(seconds):
        await asyncio.sleep(max(0, start + target - time.perf_counter()))
        begin = time.perf_counter()
        output = await asyncio.to_thread(
            subprocess.check_output,
            [
                "docker",
                "stats",
                "--no-stream",
                "--no-trunc",
                "--format",
                "{{json .}}",
                *ids,
            ],
            text=True,
            timeout=12,
        )
        samples.append(
            {
                "target_s": target,
                "start_s": round(begin - start, 3),
                "end_s": round(time.perf_counter() - start, 3),
                "stats": parse_stats(output, expected),
            }
        )
    return samples


def report(windows, expected):
    points = []
    for window in windows:
        samples = window.get("resources", [])
        if [s["target_s"] for s in samples] != list(sample_times(window["window_s"])):
            raise ValueError("Incomplete resource series")
        for s in samples:
            if set(s["stats"]) != set(expected) or not (
                s["target_s"] - 0.01 <= s["start_s"] <= s["end_s"]
            ):
                raise ValueError("Bad resource sample")
            points.append(s["stats"])
    result = {}
    for role in expected:
        series = [p[role] for p in points]
        fields = {"cpu_pct", "mib", "pids"}
        if not series or any(
            set(s) != fields or any(not math.isfinite(v) or v < 0 for v in s.values())
            for s in series
        ):
            raise ValueError("Bad resource metrics")
        cpu = [s["cpu_pct"] for s in series]
        result[role] = {
            "samples": len(series),
            "median_cpu_pct": round(statistics.median(cpu), 3),
            "max_cpu_pct": max(cpu),
            "max_mib": max(s["mib"] for s in series),
            "first_mib": series[0]["mib"],
            "last_mib": series[-1]["mib"],
            "max_pids": max(s["pids"] for s in series),
        }
    return result
