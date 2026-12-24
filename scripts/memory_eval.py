"""Replay the same 30 interrupted reports with and without explicit personal memory."""

import argparse
import json
import os
import secrets
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from benchmark import BASE, ROOT, project
from benchmarks.load import percentile
from benchmarks.scenarios import PRODUCTS
from fastapi.testclient import TestClient
from sqlalchemy import func, select


def measure(first, second, auth, before):
    rows = []

    def state():
        response = second.get("/api/memory", headers=auth)
        response.raise_for_status()
        return response.json()

    def ask(server, message, memory=None, expected=200):
        data = {"message": message}
        if memory:
            data["memory"] = memory
        start = time.perf_counter()
        response = server.post("/ai/draft", headers=auth, json=data)
        ms = round((time.perf_counter() - start) * 1000, 3)
        if response.status_code != expected:
            raise RuntimeError(f"Unexpected generation status {response.status_code}")
        return response.json(), ms

    def kept(answer, facts):
        text = (answer.get("draft") or {}).get("description", "")
        return all(fact in text for fact in facts)

    for i, p in enumerate(PRODUCTS):
        first_message = p.device
        continuation = f"地点是{p.site}，现在{p.symptom}。"
        facts = (p.device, p.site, p.symptom)
        keep = resume = None
        if not before:
            keep = {"keep_revision": state()["context"]["revision"]}
        initial, ms1 = ask(first, first_message, keep)
        if not before:
            slot = state()["context"]
            if slot["value"] != [first_message]:
                raise RuntimeError("Wrong or missing continuation")
            resume = {"resume_revision": slot["revision"]}
        continued, ms2 = ask(second, continuation, resume)
        row = {
            "device": p.device,
            "first_ms": ms1,
            "second_ms": ms2,
            "first_asked": bool(initial["blocking_issues"] and not initial["draft"]),
            "all_facts": kept(continued, facts),
            "second_drafted": bool(continued["draft"]),
            "repeated_chars": len(first_message),
        }
        if not before:
            response, _ = ask(first, continuation, resume, 409)
            row["one_use"] = (
                response["detail"] == "MEMORY_CHANGED"
                and state()["context"]["value"] is None
            )
        # Positive control: retype the full report. No memory is selected in either arm.
        control, ms3 = ask(second, first_message + "，" + continuation)
        row.update(retyped_all=kept(control, facts), retype_ms=ms3)

        area = f"B{i + 100}"
        use = None
        if not before:
            profile = state()["profile"]
            res = first.put(
                "/api/memory/profile",
                headers=auth,
                json={
                    "consent": True,
                    "days": 7,
                    "expected_revision": profile["revision"],
                    "device": p.device,
                    "area": area,
                },
            )
            res.raise_for_status()
            use = {"profile_revision": res.json()["revision"]}
        message = f"新情况是{p.symptom}。"
        result, ms4 = ask(second, message, use)
        row.update(
            profile_all=kept(result, (p.device, area, p.symptom)), profile_ms=ms4
        )
        if not before:
            first.delete(
                "/api/memory/profile?expected_revision=" + use["profile_revision"],
                headers=auth,
            ).raise_for_status()
            refused, _ = ask(second, message, use, 409)
            row["withdrawn"] = refused["detail"] == "MEMORY_CHANGED"
        independent, _ = ask(second, message)
        row["no_implicit_reuse"] = not kept(independent, (p.device,)) and not kept(
            independent, (area,)
        )
        rows.append(row)
    return rows


def run(opts, folder):
    key = secrets.token_urlsafe(36)
    password = secrets.token_urlsafe(16)
    for name in ("BGE_SNAPSHOT", "BGE_MODEL_DIR"):
        os.environ.pop(name, None)
    os.environ.update(
        APP_ENV="demo",
        AI_MODE="fake",
        PYTHON_DOTENV_DISABLED="1",
        JWT_SECRET=key,
        DATABASE_URL=f"sqlite:///{folder}/load.db",
        REDIS_URL="",
        SEED_DEMO="1",
        DEMO_PASSWORD=password,
        OTEL_EXPORTER_OTLP_ENDPOINT="",
        GRAPH_CHECKPOINT_PATH=f"{folder}/graph.db",
    )
    from helpdesk.store import drafts, tickets
    from main import create_app

    url = f"sqlite:///{folder}/memory.db"
    with TestClient(create_app(url)) as first, TestClient(create_app(url)) as second:
        login = first.post(
            "/auth/login", json={"username": "alpha-user", "password": password}
        )
        login.raise_for_status()
        auth = {"Authorization": "Bearer " + login.json()["access_token"]}
        rows = measure(first, second, auth, opts.before)
        with first.app.state.store.engine.connect() as db:
            counts = {
                t.name: db.scalar(select(func.count()).select_from(t))
                for t in (tickets, drafts)
            }
    expected = len(rows) * 4
    if counts["tickets"] or counts["drafts"] != expected:
        raise RuntimeError("Unexpected business writes")
    report = {
        "before": opts.before,
        "revision": BASE
        if opts.before
        else subprocess.check_output(
            ["git", "rev-parse", "HEAD"], text=True, cwd=ROOT
        ).strip(),
        "setup": "FastAPI TestClient, two app objects sharing SQLite, deterministic fake mode, no provider",
        "cases": len(rows),
        "database": counts,
        "results": {
            field: sum(row[field] for row in rows)
            for field in (
                "first_asked",
                "all_facts",
                "retyped_all",
                "profile_all",
                "no_implicit_reuse",
                "one_use",
                "withdrawn",
            )
            if field in rows[0]
        },
        "latency": {
            field: {f"p{p}": percentile([r[field] for r in rows], p) for p in (50, 95)}
            for field in ("first_ms", "second_ms", "retype_ms", "profile_ms")
        },
    }
    opts.output.mkdir(parents=True, exist_ok=False)
    for name, content in (("summary", report), ("rows", rows)):
        (opts.output / (name + ".json")).write_text(
            json.dumps(content, indent=2) + "\n"
        )
    print(json.dumps(report))


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--output", required=True, type=Path)
    cli.add_argument("--before", action="store_true")
    opts = cli.parse_args()
    with (
        project(opts.before) as root,
        tempfile.TemporaryDirectory(prefix="desk-memory-") as folder,
    ):
        sys.path.insert(0, str(root))
        run(opts, folder)


if __name__ == "__main__":
    main()
