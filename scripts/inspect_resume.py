"""Check literal equipment and place assignments in synthetic incident descriptions."""

import argparse
import asyncio
import json
import re
import sys
import tempfile
import time
from pathlib import Path

from sqlalchemy import func, insert, select

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from helpdesk.ai_service import generate_draft
from helpdesk.errors import DomainError
from helpdesk.memory import MemoryUse
from helpdesk.schema import documents, drafts, tickets, users
from helpdesk.store import Store
from scripts.benchmarks.field_score import assess
from scripts.benchmarks.loopback import meter, totals
from scripts.benchmarks.scenarios import manuals
from scripts.inspect_plan import examples

CASES = ("v01-notes", "v04-notes", "v05-notes", "v04-mixed")


def displayed_fields(message, draft):
    header = draft["description"].split("\n", 1)[0] if draft else ""
    parts = re.fullmatch(r"设备 (?P<device>.+) · 地点 (?P<site>.+)", header)
    fields = None
    if parts:
        fields = {
            k: v if v in message else "[nonliteral]"
            for k, v in parts.groupdict().items()
        }
    return fields


def observe(case, response):
    draft = response.get("draft")
    fields = displayed_fields(case["message"], draft)
    checks = assess(case, response)
    return {
        "saved": bool(draft),
        "contains_facts": checks["incident_facts"],
        "roles_match": fields == {k: case[k] for k in ("device", "site")},
        "fields": fields,
        "requested_evidence": checks.get("grounded"),
        "questions": len(response["blocking_issues"]),
    }


def location_cases():
    """Controlled triples. A named owner does not supply a place."""
    examples = [
        ("小梁", "校门口"),
        ("新同事", "临时收件点"),
        ("物业保安", "借阅台"),
        ("李经理", "设备室"),
        ("收货员", "露天站台"),
        ("阿杰", "访客通道"),
        ("客户代表", "南侧工位"),
        ("我同桌", "备品间"),
        ("组长", "茶水间"),
        ("周师傅", "外包装区"),
    ]
    result = []
    for i, (person, place) in enumerate(examples):
        device = f"Z{431 + 13 * i}"
        for family, subject, site in (
            ("owner", person, ""),
            ("place", place, place),
            ("explicit", person, place),
        ):
            message = f"{subject}的 {device} 屏幕反复熄灭。"
            if family == "explicit":
                message += f"设备所在地点是{place}。"
            result.append(
                {
                    "id": f"{i + 1:02d}-{family}",
                    "device": device,
                    "site": site,
                    "message": message + "帮我拟一份报修草稿。",
                }
            )
    return result


def location_pass(case, row):
    if not case["site"]:
        return row["asked"] and not row["saved"]
    return (
        row["saved"]
        and row["symptom"]
        and row["fields"] == {name: case[name] for name in ("device", "site")}
    )


async def locations(store, calls):
    from helpdesk.guarded import QUESTIONS

    with store.engine.begin() as db:
        db.execute(
            insert(users).values(
                id="reporter",
                username="reporter",
                role="requester",
                team_id="alpha",
                password_hash="disabled",
            )
        )
    records = []
    for case in location_cases():
        n = len(calls)
        started = time.perf_counter()
        try:
            result = await generate_draft(
                store, "reporter", case["message"], strategy="guarded", save=True
            )
        except DomainError as error:
            result = {"error": error.code}
        elapsed = round(1000 * (time.perf_counter() - started), 2)
        await asyncio.to_thread(calls.settle, n)
        usage = totals(calls[n:])
        if not usage["calls"] or usage["tokens"] is None:
            raise RuntimeError("Incomplete local model accounting")
        draft = result.get("draft")
        row = {
            "id": case["id"],
            "saved": bool(draft),
            "error": result.get("error"),
            "fields": displayed_fields(case["message"], draft),
            "asked": QUESTIONS["site"] in result.get("blocking_issues", []),
            "symptom": bool(draft and "屏幕反复熄灭" in draft["description"]),
            "calls": usage["calls"],
            "tokens": usage["tokens"],
            "ms": elapsed,
        }
        records.append({**row, "ok": location_pass(case, row)})
    return db_check(store, records, calls, sum(row["saved"] for row in records))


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
    observed = sum(
        record[k].get("saved", False)
        for record in records
        for k in ("first", "plain", "resumed")
    )
    return db_check(store, records, calls, observed)


def db_check(store, records, calls, observed):
    with store.engine.connect() as db:
        written = db.scalar(select(func.count()).select_from(drafts))
        submitted = db.scalar(select(func.count()).select_from(tickets))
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
    cli.add_argument(
        "--locations",
        action="store_true",
        help="Compare owners, places and explicitly named locations",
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
            run = locations if opt.locations else inspect
            print(
                json.dumps(
                    asyncio.run(run(desk, traffic)), ensure_ascii=False, indent=2
                )
            )
        finally:
            desk.engine.dispose()
