"""Simulate a shift of paced users at a two-process, disposable local help desk."""

import argparse
import asyncio
import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path

from benchmark import add_gateway, identity, project
from benchmarks.fixtures import SIZES, audit, seed, verify_summary
from benchmarks.load import join_timings
from benchmarks.visits import SEED, analyze, exercise
from stack_check import gateway_url, stack


def run(opts):
    opts.output.mkdir(parents=True, exist_ok=False)
    with project(opts.before) as root:
        add_gateway(root)
        manifest = identity(root, opts.before)
        manifest["harness"]["scripts/visits.py"] = hashlib.sha256(
            Path(__file__).read_bytes()
        ).hexdigest()
        manifest.update(
            visitors=opts.visitors,
            staff=8,
            scale=opts.scale,
            tickets=SIZES[opts.scale][0],
            manuals=SIZES[opts.scale][1],
            seed=SEED,
            gateway=True,
            replicas=2,
            model="off",
            started=datetime.now(UTC).isoformat(),
        )
        with stack(root, 2, gateway=True) as (compose, _):
            url = gateway_url(compose)
            print("Preparing isolated database", opts.scale, flush=True)
            password = seed(compose, opts.scale)
            print("Starting visitor sessions", opts.visitors, flush=True)
            sessions, tokens = asyncio.run(
                exercise(url, password, opts.scale, opts.visitors)
            )
            rows = [r for s in sessions for r in s["rows"]]
            logs = compose("logs", "--no-color", "--tail", str(len(rows) + 500), "api")
            join_timings(rows, logs)
            result = analyze(sessions, opts.scale, opts.visitors)
            truth = audit(compose)
            summary = {"manifest": manifest, **result, "sql": truth}
            with (opts.output / "rows.json").open("x") as dest:
                json.dump(sessions, dest, ensure_ascii=False, indent=2)
                dest.write("\n")
            verify_summary(compose, url, tokens)
            if truth["broken_links"] or not (
                truth["tickets"]
                == truth["sources"]
                == truth["receipts"]
                == truth["confirmed"]
                and truth["resolved"] >= result["paths"]["report"]["completed"]
            ):
                raise RuntimeError("Receipt or ticket integrity mismatch")
            if (
                identity(root, opts.before)["application_files"]
                != manifest["application_files"]
            ):
                raise RuntimeError("Application changed during the shift")
            with (opts.output / "summary.json").open("x") as dest:
                json.dump(summary, dest, ensure_ascii=False, indent=2)
                dest.write("\n")
            print("Outcomes", result["paths"], result["sent"], truth)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--before", action="store_true")
    parser.add_argument("--scale", choices=tuple(SIZES), default="standard")
    parser.add_argument("--visitors", type=int, choices=(20, 200), default=20)
    parser.add_argument("--output", required=True, type=Path)
    run(parser.parse_args())
