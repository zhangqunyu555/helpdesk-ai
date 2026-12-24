"""Recompute pooled outcomes from all raw windows and compare matching runs."""

import argparse
import hashlib
import json
import math
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.benchmarks import resources
from scripts.benchmarks.load import BASE, check_saves, percentile, stats


def per_minute(windows):
    """Bucket by actual client start. A six-step flow may span minute boundaries."""
    items = []
    for number, window in enumerate(windows, 1):
        length = window["window_s"]
        if length < 60:
            continue
        buckets = defaultdict(list)
        for row in window["rows"]:
            buckets[int(row["at"] // 60)].append(row)
        count = max(math.ceil(length / 60), max(buckets, default=-1) + 1)
        for minute in range(count):
            rows = buckets[minute]
            items.append(
                {
                    "round": number,
                    "start_s": minute * 60,
                    **stats(rows),
                    "max_ms": percentile([r["ms"] for r in rows], 100),
                }
            )
    return items


def matching(left, right):
    ignore = {"started", "revision", "application_files_sha256"}
    changed = {
        k
        for k in left.keys() | right.keys()
        if k not in ignore and (k not in left or k not in right or left[k] != right[k])
    }
    if changed:
        raise ValueError("Unmatched run parameters: " + ", ".join(sorted(changed)))


def combine(windows):
    if not windows:
        raise ValueError("No measurements")
    for trial in windows:
        if (
            trial["overall"] != stats(trial["rows"])
            or trial["planned"] != len(trial["rows"]) + trial["not_sent"]
            or not 0 <= trial["capacity_skips"] <= trial["not_sent"]
            or trial["completed_flows"] != len(trial["flows"])
        ):
            raise ValueError("Sample counts or percentiles do not match the raw rows")
    rows = [r for w in windows for r in w["rows"]]
    durations = [ms for w in windows for _, ms in w["flows"]]
    planned = sum(w["planned"] for w in windows)
    app = [r for r in rows if "server_ms" in r]
    sent = stats(rows)
    elapsed = sum(w["elapsed_s"] for w in windows)
    return {
        "planned": planned,
        "elapsed_s": round(elapsed, 3),
        "peak_inflight": max(w["peak_inflight"] for w in windows),
        "not_sent": planned - len(rows),
        "capacity_skips": sum(w["capacity_skips"] for w in windows),
        "all": sent,
        "within_500ms": sum(r["ok"] and r["ms"] <= 500 for r in rows),
        "completion_pct": round(100 * sent["ok"] / planned, 3),
        "goodput_per_second": round(sent["ok"] / elapsed, 2)
        if elapsed and windows[0]["window_s"]
        else None,
        "failures": dict(
            Counter(r.get("error", str(r["status"])) for r in rows if not r["ok"])
        ),
        "by_route": {
            route: stats([r for r in rows if r["route"] == route])
            for route in sorted({r["route"] for r in rows})
        },
        "backend_counts": dict(
            Counter(str(r["backend"]) for r in rows if "backend" in r)
        ),
        "nodes": {
            str(node): stats([r for r in rows if r.get("node") == node])
            for node in sorted({r.get("node", 0) for r in rows})
        },
        "intended_flows": sum(w["intended_flows"] for w in windows),
        "completed_flows": len(durations),
        "flow_p95_ms": percentile(durations, 95),
        "phases": {
            name: {
                f"p{q}_ms": percentile([r[name] for r in rows if name in r], q)
                for q in (50, 95, 99, 100)
            }
            for name in ("before_auth_ms", "auth_end_ms", "sql_ms", "max_sql_ms")
            if any(name in r for r in rows)
        },
        "paired_timings": {
            "count": len(app),
            "app_p95_ms": percentile([r["server_ms"] for r in app], 95),
            "app_p99_ms": percentile([r["server_ms"] for r in app], 99),
            "app_over_500ms": sum(r["server_ms"] > 500 for r in app),
            "outside_app_p95_ms": percentile(
                [r["ms"] - r["server_ms"] for r in app], 95
            ),
            "slow_client_with_app_under_500ms": sum(
                r["ms"] > 500 and r["server_ms"] <= 500 for r in app
            ),
        },
        "by_start_minute": per_minute(windows),
        "windows": [
            {
                "success": w["overall"]["ok"],
                "not_sent": w["not_sent"],
                "p95_ms": w["overall"]["p95_ms"],
                "p99_ms": w["overall"]["p99_ms"],
                "p95_start_lag_ms": w["p95_start_lag_ms"],
                "peak_inflight": w["peak_inflight"],
            }
            for w in windows
        ],
    }


def pilot_layout(runs):
    """Early exploratory manifests predate explicit round and duration fields."""
    counts = defaultdict(set)
    durations = set()
    for key, item in runs.items():
        label, suffix = key.rsplit("-", 1)
        counts[label].add(int(suffix))
        if label != "burst":
            durations.add(item["window_s"])
    rounds = counts.get("burst", set())
    if (
        not rounds
        or rounds != set(range(1, len(rounds) + 1))
        or any(group != rounds for group in counts.values())
        or len(durations) != 1
    ):
        raise ValueError("Inconsistent pilot layout")
    return {"repeat": len(rounds), "window_seconds": durations.pop(), "pilot": True}


def report(folder, *, pilot=False):
    manifest = json.loads((folder / "manifest.json").read_bytes())
    evidence = json.loads((folder / "summary.json").read_bytes())
    if pilot:
        if "repeat" in manifest or "window_seconds" in manifest:
            raise ValueError("Not a pilot manifest")
        manifest.update(pilot_layout(evidence["runs"]))
    sql = evidence["sql"]
    if not (
        sql["tickets"]
        == sql["sources"]
        == sql["confirmed"]
        == sql["resolved"]
        == sql["receipts"]
        and sql["events"] == sql["tickets"] * 3
        and sql["broken_links"] == sql["incomplete_histories"] == 0
    ):
        raise ValueError("SQL audit mismatch")
    metadata = {
        k: v for k, v in manifest.items() if k not in ("application_files", "harness")
    }
    for name in ("application_files", "harness"):
        metadata[name + "_sha256"] = hashlib.sha256(
            json.dumps(manifest[name], sort_keys=True).encode()
        ).hexdigest()
    groups = {}
    attempts = []
    samples = {}
    seen = set()
    for label in [*(f"mixed-{r}" for r in manifest["rates"]), "burst"]:
        data = []
        for i in range(1, manifest["repeat"] + 1):
            key = f"{label}-{i}"
            raw = (folder / (key + ".json")).read_bytes()
            trial = json.loads(raw)
            if trial["planned"] != (
                48 if label == "burst" else int(label[6:]) * manifest["window_seconds"]
            ):
                raise ValueError("Wrong planned window size")
            if evidence["runs"][key] != {
                k: v for k, v in trial.items() if k not in ("rows", "flows")
            }:
                raise ValueError("Reported window differs from raw data")
            for tid, _ in trial["flows"]:
                if tid in seen:
                    raise ValueError("Workflow ticket reused")
                seen.add(tid)
            samples[key] = hashlib.sha256(raw).hexdigest()
            data.append(trial)
            attempts.extend(r for r in trial["rows"] if r["route"] == "draft")
        groups[label] = combine(data)
        if manifest.get("sample_resources") and label != "burst":
            groups[label]["resources"] = resources.report(
                data, resources.roles(manifest["replicas"], manifest["gateway"])
            )
        elif any("resources" in w for w in data):
            raise ValueError("Unexpected resource series")
    if (
        len(seen) != evidence["completed"]
        or len(seen) > sql["tickets"]
        or set(samples) != set(evidence["runs"])
    ):
        raise ValueError("Incomplete window or workflow set")
    result = {"manifest": metadata, "raw_sha256": samples, "sql": sql, "groups": groups}
    if manifest.get("manual_keys"):
        result["saves"] = check_saves(
            attempts,
            evidence["saves"],
            confirmed=sql["confirmed"],
            legacy=manifest["revision"] == BASE,
        )
    return result


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("run", type=Path)
    cli.add_argument(
        "--compare",
        type=Path,
        help="A second run with identical scenario parameters and load driver",
    )
    cli.add_argument("--output", type=Path, required=True)
    opts = cli.parse_args()
    first = report(opts.run)
    out = first
    if opts.compare:
        other = report(opts.compare)
        matching(first["manifest"], other["manifest"])
        out = {"before": first, "after": other}
    with opts.output.open("x") as f:
        json.dump(out, f, ensure_ascii=False, indent=2, sort_keys=True)
        f.write("\n")


if __name__ == "__main__":
    main()
