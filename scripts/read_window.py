"""Internal ASGI probe. Sent to each disposable API image by restore_drill.py."""

import hashlib
import json
import logging
import re
import sys
import time


def target_tables(sql):
    if (
        not sql.lstrip().upper().startswith("SELECT ")
        or ";" in sql
        or re.search(r"\bFOR\s+UPDATE\b", sql, re.IGNORECASE)
    ):
        return []
    targets = {"tickets", "ticket_counts", "documents", "manual_postings"}
    names = set(re.findall(r"\b(?:from|join)\s+[\x60]?([a-z_]+)", sql.lower()))
    return sorted(names) if names and names <= targets else []


def plan_nodes(tree):
    # Only numeric iterator output. Do not export a plan, parameters or SQL text.
    counts = re.findall(
        r"\(actual time=[^()]*?\brows=([.0-9eE+-]+)\s+loops=(\d+)\)", tree
    )
    if not counts:
        raise ValueError("No MySQL execution counters")
    return [{"rows": float(rows), "loops": int(loops)} for rows, loops in counts]


def diagnose(engine, request):
    from sqlalchemy import event

    selected = []

    def record(conn, cursor, stmt, params, context, many):
        tables = target_tables(stmt)
        if tables and not many:
            selected.append((tables, stmt, params, cursor.rowcount))

    event.listen(engine, "after_cursor_execute", record)
    try:
        request()
    finally:
        event.remove(engine, "after_cursor_execute", record)

    results = []
    with engine.connect() as conn:
        for tables, statement, parameters, returned in selected:
            tree = conn.exec_driver_sql(
                "EXPLAIN ANALYZE " + statement, parameters
            ).scalar_one()
            results.append(
                {"tables": tables, "returned": returned, "operators": plan_nodes(tree)}
            )
    return results


def read_window(password):
    from fastapi.testclient import TestClient

    from main import app

    logging.disable(logging.INFO)
    with TestClient(app) as http:

        def login(name):
            auth = http.post(
                "/auth/login", json={"username": name, "password": password}
            )
            auth.raise_for_status()
            return {"Authorization": "Bearer " + auth.json()["access_token"]}

        reporter, agent = login("r00000"), login("a00")

        def single(kind, i):
            slot = 2 * i
            q = f"A{100 + slot} E{1000 + slot}" if kind == "exact" else "网络中断"
            start = time.perf_counter()
            r = (
                http.get("/api/tickets/summary", headers=agent)
                if kind == "summary"
                else http.post(
                    "/api/manuals/search", headers=reporter, json={"query": q}
                )
            )
            elapsed = round((time.perf_counter() - start) * 1000, 3)
            r.raise_for_status()
            data = r.json()
            if kind == "summary":
                if not data["open"] or not data["mine"]:
                    raise ValueError("Empty summary")
                facts = data
            else:
                facts = [
                    [
                        doc[k]
                        for k in (
                            "id",
                            "version",
                            "excerpt_start",
                            "excerpt_end",
                            "excerpt",
                        )
                    ]
                    for doc in data["sources"]
                ]
                if not facts or (kind == "exact" and facts[0][0] != f"guide{slot:05d}"):
                    raise ValueError("Wrong or empty top result")
            digest = hashlib.sha256(
                json.dumps(facts, sort_keys=True).encode()
            ).hexdigest()
            return [elapsed, digest]

        groups = {"summary": [], "exact": [], "generic": []}
        for i in range(21):
            for label, items in groups.items():
                record = single(label, i)
                if i:
                    items.append(record)
        # Diagnose one additional request per route only after the 60 timed reads.
        groups["plans"] = {
            kind: diagnose(app.state.store.engine, lambda key=kind: single(key, 1))
            for kind in ("exact", "generic", "summary")
        }
        return groups


if __name__ == "__main__":
    if sys.argv[1:] != ["--disposable"]:
        raise SystemExit("Run scripts/restore_drill.py")
    print(json.dumps(read_window(sys.stdin.readline().strip())))
