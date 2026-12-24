"""Compare trusted builds in disposable Compose stacks. No external traffic targets."""

import argparse
import asyncio
import hashlib
import json
import platform
import shutil
import subprocess
import tarfile
import tempfile
import time
from contextlib import AsyncExitStack, contextmanager
from datetime import UTC, datetime
from pathlib import Path

import httpx
from benchmarks import resources
from benchmarks.fixtures import (
    SIZES,
    audit,
    draft_snapshot,
    login,
    seed,
    verify_summary,
)
from benchmarks.load import (
    BASE,
    CLIENTS,
    SlotClients,
    burst,
    check_saves,
    join_timings,
    measure,
    mix,
)
from stack_check import ROOT, api_url, gateway_url, stack


@contextmanager
def project(before, *, revision=BASE):
    if not before:
        yield ROOT
        return
    with tempfile.TemporaryDirectory(prefix="desk-before-") as tmp:
        folder = Path(tmp)
        archive = folder / "before.tar"
        subprocess.run(
            ["git", "archive", "-o", str(archive), revision], cwd=ROOT, check=True
        )
        with tarfile.open(archive) as tar:
            tar.extractall(folder, filter="data")
        # tar's data filter uses the host umask for directories. The container
        # UID must be able to enumerate Alembic revisions even under umask 077.
        for path in folder.rglob("*"):
            if path.is_dir():
                path.chmod(0o755)
            elif path.is_file():
                path.chmod(0o755 if path.stat().st_mode & 0o100 else 0o644)
        yield folder


def add_gateway(root):
    # Supply the identical ingress for archived and current code. Only copy into
    # the disposable, already-unpacked baseline, never the developer checkout.
    if root != ROOT:
        for name in ("compose.ha.yaml", "deploy/haproxy.cfg"):
            shutil.copy2(ROOT / name, root / name)


def identity(root, before, *, revision=BASE):
    source = [*root.glob("helpdesk/*.py"), *root.glob("migrations/versions/*.py")]
    source += [
        root / f for f in ("main.py", "Dockerfile", "compose.yaml", "requirements.txt")
    ]
    harness = [
        *ROOT.glob("scripts/benchmarks/*.py"),
        ROOT / "scripts/benchmark.py",
        ROOT / "scripts/stack_check.py",
    ]

    def hashes(folder, files):
        return {
            str(p.relative_to(folder)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(files)
        }

    if not before:
        revision = subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True
        ).strip()
    return {
        "revision": revision,
        "application_files": hashes(root, source),
        "harness": hashes(ROOT, harness),
        "client_python": platform.python_version(),
        "ingress_files": hashes(
            ROOT, [ROOT / "compose.ha.yaml", ROOT / "deploy/haproxy.cfg"]
        ),
        "client_httpx": httpx.__version__,
        "docker": subprocess.check_output(
            [
                "docker",
                "info",
                "--format",
                "{{.ServerVersion}} {{.Architecture}} cpus={{.NCPU}} memory={{.MemTotal}}",
            ],
            text=True,
        ).strip(),
    }


async def phase(urls, tokens, tasks, seconds, *, ids=(), roles=(), slots=False):
    connections = 1 if slots else CLIENTS
    async with AsyncExitStack() as ctx:
        clients = [
            await ctx.enter_async_context(
                httpx.AsyncClient(
                    base_url=url,
                    trust_env=False,
                    timeout=15,
                    limits=httpx.Limits(
                        max_connections=connections,
                        max_keepalive_connections=connections,
                        # Expire client connections before Uvicorn's idle cutoff.
                        keepalive_expiry=2.0,
                    ),
                )
            )
            for url in (urls * CLIENTS if slots else urls)
        ]
        if slots:
            clients = [SlotClients(clients)]
        if not ids or not seconds:
            return await measure(clients, tokens, tasks, seconds)
        async with asyncio.TaskGroup() as group:
            monitor = group.create_task(resources.collect(ids, roles, seconds))
            value = await measure(clients, tokens, tasks, seconds)
        value["resources"] = monitor.result()
        return value


def run(opts):
    out = opts.output
    out.mkdir(exist_ok=False, parents=True)

    def save(value, name):
        with (out / (name + ".json")).open("x") as f:
            json.dump(value, f, ensure_ascii=False, indent=2)
            f.write("\n")

    with project(opts.before) as root:
        if opts.gateway:
            add_gateway(root)
        data = {
            "gateway": opts.gateway,
            "started": datetime.now(UTC).isoformat(),
            **identity(root, opts.before),
            "scale": opts.scale,
            "tickets": SIZES[opts.scale][0],
            "manuals": SIZES[opts.scale][1],
            "replicas": opts.replicas,
            "rates": opts.rates,
            "model": "off",
            "client_idle_seconds": 2.0,
            "client_pool": "slots" if opts.slot_clients else "shared",
            "manual_keys": True,
            "repeat": opts.repeat,
            "window_seconds": opts.seconds,
            "seed": 42,
        }
        roles = resources.roles(opts.replicas, opts.gateway)
        if opts.sample_resources:
            data["sample_resources"] = True
        save(data, "manifest")
        with stack(root, opts.replicas, gateway=opts.gateway) as (compose, _):
            urls = (
                [gateway_url(compose)]
                if opts.gateway
                else [api_url(compose, i + 1) for i in range(opts.replicas)]
            )
            print("Seeding isolated MySQL", SIZES[opts.scale], flush=True)
            started = time.monotonic()
            pw = seed(compose, opts.scale)
            print("Seed seconds", round(time.monotonic() - started, 2), flush=True)
            tokens = login(urls[0], pw)
            for url in urls:
                verify_summary(compose, url, tokens)
            # Warm the same set of users on every worker before timing.
            for url in urls:

                async def warm(base):
                    async with httpx.AsyncClient(
                        base_url=base, trust_env=False, timeout=30
                    ) as c:
                        for i, t in enumerate(tokens.values()):
                            r = await c.post(
                                "/api/manuals/search",
                                headers={"Authorization": "Bearer " + t},
                                json={"query": f"A{100 + i} E{1000 + i}"},
                            )
                            if (
                                r.status_code != 200
                                or r.json()["sources"][0]["id"] != f"guide{i:05d}"
                            ):
                                raise RuntimeError(
                                    f"Search warmup failed on user {i} with {r.status_code}"
                                )

                asyncio.run(warm(url))
            ids = (
                resources.targets(compose, opts.replicas, opts.gateway)
                if opts.sample_resources
                else []
            )
            completed = set()
            attempts = []
            reports = {}

            def record(label, tasks, duration):
                value = asyncio.run(
                    phase(
                        urls,
                        tokens,
                        tasks,
                        duration,
                        ids=ids,
                        roles=roles,
                        slots=opts.slot_clients,
                    )
                )
                logs = compose(
                    "logs",
                    "--no-color",
                    "--tail",
                    str(len(value["rows"]) + 500),
                    "api",
                )
                value["timings"] = join_timings(value["rows"], logs)
                save(value, label)
                attempts.extend(r for r in value["rows"] if r["route"] == "draft")
                reports[label] = {
                    k: v for k, v in value.items() if k not in ("rows", "flows")
                }
                for tid, _ms in value["flows"]:
                    if tid in completed:
                        raise RuntimeError("Duplicate business ticket in two flows")
                    completed.add(tid)
                print(
                    label,
                    value["overall"],
                    "unsent",
                    value["not_sent"],
                    "flows",
                    value["completed_flows"],
                    flush=True,
                )

            for trial in range(opts.repeat):
                for rate in opts.rates:
                    record(
                        f"mixed-{rate}-{trial + 1}",
                        mix(rate, opts.seconds),
                        opts.seconds,
                    )
                    time.sleep(1)
                record(f"burst-{trial + 1}", burst(), 0)
                time.sleep(1)
            for url in urls:
                verify_summary(compose, url, tokens)
            truth = audit(compose)
            saves = draft_snapshot(compose, legacy=opts.before)
            save(
                {
                    "runs": reports,
                    "sql": truth,
                    "completed": len(completed),
                    "saves": saves,
                },
                "summary",
            )
            print(
                "Manual saves",
                check_saves(
                    attempts, saves, confirmed=truth["confirmed"], legacy=opts.before
                ),
                flush=True,
            )
            print("SQL", truth, flush=True)
            if truth["broken_links"] or not (
                truth["tickets"]
                == truth["sources"]
                == truth["receipts"]
                == truth["confirmed"]
            ):
                raise RuntimeError("Ticket/receipt integrity check failed")
            if len(completed) > truth["resolved"] or truth["incomplete_histories"]:
                raise RuntimeError(
                    "Some workflows did not reach their committed final state"
                )
            if (
                identity(root, opts.before)["application_files"]
                != data["application_files"]
            ):
                raise RuntimeError("Source changed during benchmark")


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument(
        "--before", action="store_true", help="Use the pinned pre-change tree from Git"
    )
    cli.add_argument("--scale", choices=list(SIZES), default="standard")
    cli.add_argument(
        "--rates",
        nargs="+",
        type=int,
        default=[10, 40, 100],
        help="Requests/s. Above 200, use at most 30 s and 200,000 timed requests in total.",
    )
    cli.add_argument("--seconds", type=int, default=30)
    cli.add_argument(
        "--gateway",
        action="store_true",
        help="Measure through the health-checked HAProxy ingress",
    )
    cli.add_argument(
        "--slot-clients",
        action="store_true",
        help="Use one HTTP client per in-flight slot at the same gateway, keeping the total connection limit",
    )
    cli.add_argument(
        "--sample-resources",
        action="store_true",
        help="Take Docker CPU and memory snapshots every 30 seconds during timed windows",
    )
    cli.add_argument("--replicas", type=int, choices=[1, 2], default=1)
    cli.add_argument("--repeat", type=int, choices=range(1, 6), default=1)
    cli.add_argument("--output", type=Path, required=True, help="New local directory")
    opts = cli.parse_args()
    if (
        not 5 <= opts.seconds <= 1800
        or len(set(opts.rates)) != len(opts.rates)
        or any(
            rate * opts.seconds % 50 or rate <= 0 or rate > 800 for rate in opts.rates
        )
    ):
        cli.error(
            "Choose distinct rates 1–800, 5–1800 seconds and multiples of 50 requests"
        )
    if opts.slot_clients and not opts.gateway:
        cli.error("Slot clients require a single gateway endpoint")
    if max(opts.rates) > 200 and (
        opts.seconds > 30 or sum(opts.rates) * opts.seconds * opts.repeat > 200_000
    ):
        cli.error("Above 200 requests/s use at most 30 s and 200,000 timed requests")
    if opts.sample_resources and opts.seconds < 30:
        cli.error("Resource sampling requires a window of at least 30 seconds")
    run(opts)


if __name__ == "__main__":
    main()
