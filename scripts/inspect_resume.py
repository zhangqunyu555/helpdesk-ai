"""Can a user resolve the four observed equipment-role errors by confirming the code?"""

import argparse
import asyncio
import json
import re
import sys
import tempfile
from pathlib import Path

from sqlalchemy import func, insert, select

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from helpdesk.ai_service import generate_draft
from helpdesk.errors import DomainError
from helpdesk.memory import MemoryUse
from helpdesk.schema import documents, drafts, tickets, users
from helpdesk.store import Store
from scripts.benchmarks.field_score import assess
from scripts.benchmarks.loopback import meter
from scripts.benchmarks.scenarios import manuals
from scripts.inspect_plan import examples

CASES = ("v01-notes", "v04-notes", "v05-notes", "v04-mixed")


def observe(case, response):
    draft = response.get("draft")
    header = draft["description"].split("\n", 1)[0] if draft else ""
    expected = f"设备 {case['device']} · 地点 {case['site']}"
    parts = re.fullmatch(r"设备 (?P<device>.+) · 地点 (?P<site>.+)", header)
    fields = None
    if parts:
        fields = {
            k: v if v in case["message"] else "[nonliteral]"
            for k, v in parts.groupdict().items()
        }
    checks = assess(case, response)
    return {
        "saved": bool(draft),
        "contains_facts": checks["incident_facts"],
        "roles_match": header == expected,
        "fields": fields,
        "requested_evidence": checks.get("grounded"),
        "questions": len(response["blocking_issues"]),
    }


async def inspect(store, calls):
    items = examples()
    with store.engine.begin() as db:
        db.execute(
            insert(users),
            [
                {
                    "id": k,
                    "username": k,
                    "role": "requester",
                    "team_id": "alpha",
                    "password_hash": "disabled",
                }
                for k in CASES
            ],
        )
        db.execute(insert(documents), list(manuals()))

    async def run(key, message, memory=None):
        start = len(calls)
        try:
            response = await generate_draft(
                store,
                key,
                message,
                strategy="guarded",
                memory=memory,
                session_version=1,
                save=True,
            )
        except DomainError as error:
            return {"error": error.code}, None
        finally:
            await asyncio.to_thread(calls.settle, start)
        context = (response.get("memory") or {}).get("context_revision")
        return observe(items[key], response), context

    records = []
    for key in CASES:
        case = items[key]
        initial, revision = await run(
            key, case["message"], MemoryUse(keep_revision="empty")
        )
        # No new location, symptom or manual clue in either second message.
        confirmation = f"设备编号是 {case['device']}。"
        plain, _ = await run(key, confirmation)
        if revision and not initial.get("saved"):
            resumed, _ = await run(
                key, confirmation, MemoryUse(resume_revision=revision)
            )
        else:
            resumed = {"skipped": True}
        records.append(
            {
                "id": key,
                "confirmation": confirmation,
                "first": initial,
                "plain": plain,
                "resumed": resumed,
            }
        )
    with store.engine.connect() as db:
        written = db.scalar(select(func.count()).select_from(drafts))
        submitted = db.scalar(select(func.count()).select_from(tickets))
    observed = sum(
        record[k].get("saved", False)
        for record in records
        for k in ("first", "plain", "resumed")
    )
    if submitted or written != observed or not calls:
        raise RuntimeError("No inference or unexpected database outcome")
    return {
        "results": records,
        "drafts": written,
        "tickets": submitted,
        "model_calls": len(calls),
    }


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument(
        "--port", required=True, type=int, help="Trusted model on 127.0.0.1"
    )
    opt = cli.parse_args()
    if not 1024 <= opt.port <= 65535:
        cli.error("Expected a loopback port above 1023")
    with (
        tempfile.TemporaryDirectory(prefix="incident-confirm-") as tmp,
        meter(opt.port) as traffic,
    ):
        desk = Store(f"sqlite:///{tmp}/cases.db")
        try:
            print(
                json.dumps(
                    asyncio.run(inspect(desk, traffic)), ensure_ascii=False, indent=2
                )
            )
        finally:
            desk.engine.dispose()
