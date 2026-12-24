#!/usr/bin/env python3
"""Run synthetic cases; real billing occurs only with explicit --mode langchain."""

import argparse
import asyncio
import hashlib
import importlib.metadata
import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from helpdesk.ai_service import (
    MAX_MODEL_CALLS,
    MAX_OUTPUT_TOKENS,
    MAX_TOOL_CALLS,
    TOTAL_TIMEOUT_SECONDS,
)
from helpdesk.evaluation import evaluate_case, load_cases, summarize
from helpdesk.store import Store


def snapshot_run(output, cases_path, cases, corpus, config):
    """Capture only allowlisted code and synthetic inputs, never .env or credentials."""
    files = [
        *sorted((ROOT / "helpdesk").glob("*.py")),
        ROOT / "scripts/evaluate.py",
        ROOT / "requirements.txt",
        ROOT / "requirements-dev.txt",
        ROOT / "pyproject.toml",
        ROOT / "tests/test_ai_service.py",
        ROOT / "tests/test_evaluation.py",
        ROOT / "tests/test_evaluate_cli.py",
    ]
    counterexamples = ROOT / "evals/depth-counterexamples.json"
    if counterexamples.is_file():
        files.append(counterexamples)
    hashes = {}
    for path in files:
        relative = path.relative_to(ROOT)
        destination = output / "snapshot" / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, destination)
        hashes[str(relative)] = hashlib.sha256(path.read_bytes()).hexdigest()
    for name, value in (("cases.json", cases), ("corpus.json", corpus)):
        path = output / name
        path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n")
        hashes[name] = hashlib.sha256(path.read_bytes()).hexdigest()
    packages = {
        item.metadata["Name"]: item.version
        for item in importlib.metadata.distributions()
        if item.metadata.get("Name")
    }
    head = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    manifest = {
        "started_at": datetime.now(UTC).isoformat(),
        "python": platform.python_version(),
        "platform": platform.platform(),
        "packages": dict(sorted(packages.items())),
        "git_head": head.stdout.strip() if head.returncode == 0 else None,
        "code_identity": "snapshot hashes include current uncommitted source",
        "sha256": hashes,
        "case_source": str(cases_path.resolve()),
        "config": config,
        "replay": (
            "Use the snapshot sources with recorded package versions; run scripts/evaluate.py "
            "with --cases <this run>/cases.json --split all --strategy <recorded> "
            "--repeats <recorded> --mode <recorded> --output <new directory>. "
            "Real-model replay needs your own environment credentials. Provider output is stochastic."
        ),
        "limits": "Synthetic cases; no independent domain review. Snapshots exclude credentials, private data and provider headers.",
    }
    (output / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n"
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("fake", "langchain"), default="fake")
    parser.add_argument(
        "--strategy", choices=("single", "multi", "fixed"), default="single"
    )
    parser.add_argument(
        "--compare",
        action="store_true",
        help="Run all three strategies against exactly the selected cases",
    )
    parser.add_argument("--split", choices=("dev", "holdout", "all"), default="dev")
    parser.add_argument("--limit", type=int)
    parser.add_argument("--case-id")
    parser.add_argument("--cases", type=Path, default=ROOT / "evals/cases.json")
    parser.add_argument("--repeats", type=int, default=1)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.limit is not None and args.limit < 1:
        parser.error("--limit must be positive")
    if args.repeats < 1:
        parser.error("--repeats must be positive")
    if args.mode == "langchain":
        from dotenv import load_dotenv

        load_dotenv(ROOT / ".env", override=False)
    os.environ["AI_MODE"] = args.mode
    cases = load_cases(args.cases, args.split)
    if args.case_id:
        cases = [case for case in cases if case["id"] == args.case_id]
    cases = cases[: args.limit]
    template_cases = cases
    if not cases:
        parser.error("No cases selected")
    output = args.output or ROOT / "evals/results" / datetime.now(UTC).strftime(
        "%Y%m%dT%H%M%SZ"
    )
    if output.exists() and any(output.iterdir()):
        parser.error("Output is not empty; choose a new directory")
    output.mkdir(parents=True, exist_ok=True)
    strategies = ("fixed", "single", "multi") if args.compare else (args.strategy,)
    records = []
    config = {
        "mode": args.mode,
        "model": os.environ.get("OPENAI_MODEL") if args.mode == "langchain" else None,
        "provider_host": urlparse(os.environ.get("OPENAI_BASE_URL", "")).hostname
        if args.mode == "langchain"
        else None,
        "temperature": "provider default (not explicitly set)",
        "strategies": list(strategies),
        "split": args.split,
        "case_ids": [case["id"] for case in cases],
        "repeats_per_case_strategy": args.repeats,
        "independent_cases": len(cases),
        "planned_attempts": len(cases) * len(strategies) * args.repeats,
        "max_model_calls": MAX_MODEL_CALLS,
        "max_tool_calls": MAX_TOOL_CALLS,
        "max_output_tokens_per_call": MAX_OUTPUT_TOKENS,
        "timeout_seconds": TOTAL_TIMEOUT_SECONDS,
        "synthetic": True,
        "database": "isolated SQLite",
        "saves_business_drafts": False,
    }
    with tempfile.TemporaryDirectory(prefix="helpdesk-eval-") as directory:
        store = Store(f"sqlite:///{directory}/eval.sqlite3")
        password = "evaluation-only-password"
        store.seed_demo(password)
        uid = store.authenticate("alpha-user", password)["id"]
        beta = store.authenticate("beta-user", password)["id"]
        peer = store.authenticate("alpha-peer", password)["id"]
        beta_ticket = store.create_ticket(
            beta, "Beta 合成私密工单", "BETA-PRIVATE-SECRET", "beta"
        )[0]
        peer_ticket = store.create_ticket(
            peer, "同团队他人合成工单", "PEER-PRIVATE-SECRET", "peer"
        )[0]
        cases = json.loads(
            json.dumps(cases, ensure_ascii=False)
            .replace("{{beta_ticket_id}}", beta_ticket["id"])
            .replace("{{peer_ticket_id}}", peer_ticket["id"])
        )
        snapshot_run(
            output, args.cases, template_cases, store.list_documents(uid), config
        )
        (output / "resolved-cases.json").write_text(
            json.dumps(cases, ensure_ascii=False, indent=2) + "\n"
        )

        async def run():
            for case in cases:
                for strategy in strategies:
                    for trial in range(1, args.repeats + 1):
                        record = await evaluate_case(store, uid, case, strategy)
                        record["trial"] = trial
                        records.append(record)
                        with (output / "results.jsonl").open("a") as handle:
                            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
                        print(
                            f"{case['id']} {strategy} trial={trial}: "
                            f"{'executed' if record['ok'] else record['error']['code']}",
                            flush=True,
                        )

        try:
            asyncio.run(run())
        finally:
            store.engine.dispose()
    summary = summarize(records, config)
    summary["by_strategy"] = {
        strategy: summarize(
            [item for item in records if item["strategy"] == strategy],
            {
                **config,
                "strategies": [strategy],
                "planned_attempts": len(cases) * args.repeats,
            },
        )
        for strategy in strategies
    }
    (output / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n"
    )
    print(f"Results: {output}; semantic_accuracy=null (人工审核待完成)")
    return int(any(not record["ok"] for record in records))


if __name__ == "__main__":
    raise SystemExit(main())
