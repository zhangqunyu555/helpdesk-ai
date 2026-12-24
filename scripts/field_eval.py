"""Run a fixed synthetic cohort against a local model or exercise scoring in fake mode."""

import argparse
import asyncio
import hashlib
import importlib.metadata
import json
import os
import platform
import random
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager, nullcontext
from datetime import UTC, datetime
from pathlib import Path

from benchmark import BASE, ROOT, project
from benchmarks import scenarios
from benchmarks.field_score import assess, summary
from benchmarks.loopback import meter, totals
from sqlalchemy import func, insert, select


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def manifest(root, opts, cases):
    files = [*root.glob("helpdesk/*.py")]
    tests = [Path(__file__), *ROOT.glob("scripts/benchmarks/*.py")]
    return {
        "revision": BASE
        if opts.before
        else subprocess.check_output(
            ["git", "rev-parse", "HEAD"], text=True, cwd=ROOT
        ).strip(),
        "app": {path.name: digest(path) for path in sorted(files)},
        "harness": {path.name: digest(path) for path in sorted(tests)},
        "cohort_sha256": hashlib.sha256(
            json.dumps(cases, sort_keys=True).encode()
        ).hexdigest(),
        "python": platform.python_version(),
        "packages": {
            name: importlib.metadata.version(name)
            for name in ("langchain", "langchain-openai", "openai", "sqlalchemy")
        },
        "split": opts.split,
        "count": len(cases),
        "strategy": opts.strategy,
        "mode": "local-model" if opts.port else "fake",
        "model_tag": opts.tag,
        "encoder": digest(opts.encoder / "model.safetensors") if opts.encoder else None,
        "db": "isolated SQLite, authorized tools, no draft writes",
        "synthetic": True,
        "seed": 42,
    }


@contextmanager
def fixtures(*, split=None):
    from helpdesk.store import Store, documents, drafts, tickets, users

    with tempfile.TemporaryDirectory(prefix="field-eval-") as folder:
        url = f"sqlite:///{folder}/field.db"
        store = Store(url)
        records = list(scenarios.tickets())
        if split == "fresh":
            from benchmarks import fresh

            records.extend(scenarios.tickets(fresh.PRODUCTS))
        try:
            with store.engine.begin() as db:
                db.execute(
                    insert(users),
                    [
                        {
                            "id": user,
                            "username": user,
                            "team_id": team,
                            "role": "requester",
                            "password_hash": "disabled",
                        }
                        for user, team in (
                            ("reporter", "alpha"),
                            ("peer", "alpha"),
                            ("remote", "beta"),
                        )
                    ],
                )
                db.execute(insert(documents), list(scenarios.manuals()))
                if split == "fresh":
                    db.execute(insert(documents), list(fresh.manuals()))
                if split == "transfer":
                    from benchmarks.transfer import manuals as additional_manuals

                    db.execute(insert(documents), list(additional_manuals()))
                db.execute(insert(tickets), records)
                if "manual_postings" in documents.metadata.tables:
                    from helpdesk.manual_index import rebuild

                    rebuild(db)
        finally:
            store.engine.dispose()
        store = Store(url, initialize=False)
        try:
            yield store
            with store.engine.connect() as db:
                if db.scalar(select(func.count()).select_from(drafts)) or db.scalar(
                    select(func.count()).select_from(tickets)
                ) != len(records):
                    raise RuntimeError("Evaluation changed the business tables")
        finally:
            store.engine.dispose()


def write(value, path):
    path.write_text(
        json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    )


async def run(opts, root):
    from helpdesk.ai_service import STRATEGIES, generate_draft
    from helpdesk.store import DomainError

    if opts.strategy not in STRATEGIES:
        raise ValueError("Strategy not available in this revision")
    cohort = scenarios.cases(opts.split)
    random.Random(42).shuffle(cohort)
    cohort = cohort[: opts.limit]
    out = opts.output
    spec = manifest(root, opts, cohort)
    out.mkdir(exist_ok=opts.resume, parents=True)
    rows = []
    if opts.resume and (out / "manifest.json").exists():
        if json.loads((out / "manifest.json").read_text())["spec"] != spec:
            raise ValueError("Resume refused. Dataset, environment or source changed.")
        for line in (out / "rows.jsonl").read_text().splitlines():
            row = json.loads(line)
            if row["id"] != cohort[len(rows)]["id"]:
                raise ValueError("Previous rows are not the expected cohort prefix")
            rows.append(row)
    else:
        if any(out.iterdir()):
            raise ValueError("Use an empty output directory")
        write(
            {"spec": spec, "started": datetime.now(UTC).isoformat()},
            out / "manifest.json",
        )
        write(cohort, out / "cases.json")
    os.environ.update(AI_MODE="fake", PYTHON_DOTENV_DISABLED="1")
    with (
        fixtures(split=opts.split) as store,
        meter(opts.port) if opts.port else nullcontext([]) as calls,
        (out / "rows.jsonl").open("a") as log,
    ):
        if opts.encoder:
            from helpdesk.embeddings import BGE, Index, build, pages

            encoder = BGE(opts.encoder)
            with tempfile.TemporaryDirectory(prefix="desk-field-index-") as temp:
                directory = Path(temp) / "index"
                build(pages(store.engine), encoder, directory)
                store.semantic = Index(encoder, directory)
        for i, case in enumerate(cohort[len(rows) :], len(rows)):
            result = error = None
            start = len(calls)
            began = time.perf_counter()
            try:
                result = await generate_draft(
                    store,
                    "reporter",
                    case["message"],
                    strategy=opts.strategy,
                    save=False,
                )
            except DomainError as exc:
                error = exc.code
            elapsed = round((time.perf_counter() - began) * 1000, 2)
            # Charge any late completion to the correct case. Never turn a timeout
            # into success or add the meter's waiting time to service latency.
            if opts.port:
                await asyncio.to_thread(calls.settle, start)
            settled_ms = round((time.perf_counter() - began) * 1000, 2)
            used = calls[start:]
            checks = assess(case, result)
            record = {
                "id": case["id"],
                "family": case["family"],
                "expected": case["expected"],
                "ms": elapsed,
                "meter_settle_ms": round(settled_ms - elapsed, 2),
                "error": error,
                "checks": checks,
                "draft": bool((result or {}).get("draft")),
                "tools": [
                    item["name"]
                    for item in (result or {}).get("trace", [])
                    if item["event"] == "tool"
                ],
                "provider": used,
                **totals(used),
                "result": {
                    k: v
                    for k, v in (result or {}).items()
                    if k
                    in (
                        "draft",
                        "answer",
                        "citations",
                        "sources",
                        "blocking_issues",
                        "metrics",
                        "usage",
                        "trace",
                    )
                },
            }
            log.write(
                json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n"
            )
            log.flush()
            rows.append(record)
            print(
                i + 1,
                len(cohort),
                case["id"],
                elapsed,
                error or ("pass" if checks["pass"] else "review"),
                record["calls"],
                record["tokens"],
                flush=True,
            )
            if len(rows) >= 3 and all(
                any(c["status"] == "transport_error" for c in r["provider"])
                for r in rows[-3:]
            ):
                raise ConnectionError(
                    "Three consecutive local transport failures. Restore the server and resume."
                )
    if manifest(root, opts, cohort) != spec:
        raise RuntimeError("Evaluation sources changed")
    if opts.port and not sum(row["calls"] for row in rows):
        raise RuntimeError("No local inference observed")
    report = summary(rows)
    report.update(completed=datetime.now(UTC).isoformat(), writes=0)
    write(report, out / "summary.json")
    print(json.dumps(report["all"], ensure_ascii=False))


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--before", action="store_true")
    cli.add_argument(
        "--split",
        choices=["dev", "holdout", "challenge", "transfer", "fresh"],
        default="dev",
    )
    cli.add_argument(
        "--port",
        type=int,
        help="Only a local OpenAI-compatible server on 127.0.0.1, model default_model",
    )
    cli.add_argument(
        "--tag", help="Local model and quantization tag. Never pass credentials."
    )
    cli.add_argument("--encoder", type=Path, help="Optional local BGE model directory")
    cli.add_argument("--strategy", default="single")
    cli.add_argument("--output", type=Path, required=True)
    cli.add_argument("--limit", type=int, help="Smoke test the dev set only")
    cli.add_argument(
        "--resume",
        action="store_true",
        help="Continue a previously interrupted identical run",
    )
    opts = cli.parse_args()
    if opts.before and opts.encoder:
        cli.error("The pinned baseline has no vector index")
    if opts.limit is not None and (opts.limit < 1 or opts.split != "dev"):
        cli.error("Choose a positive dev sample")
    if opts.port is not None and (not 1024 <= opts.port <= 65535 or not opts.tag):
        cli.error("Use a loopback server port above 1023 and provide --tag")
    with project(opts.before) as root:
        sys.path.insert(0, str(root))
        asyncio.run(run(opts, root))


if __name__ == "__main__":
    main()
