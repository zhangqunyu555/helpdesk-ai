"""Upgrade a populated v006 and restore its pre-upgrade snapshot onto a fresh MySQL volume."""

import argparse
import json
import os
import re
import secrets
import subprocess
import sys
import tempfile
import time
from contextlib import ExitStack
from pathlib import Path

import httpx

MYSQL = (
    "mysql:8.4@sha256:40cbe63f35f4ebcf8261d4bf3eceabce8a7d0043fef38b36315206a0c91a60ea"
)
ROOT_SQL = 'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" mysql --protocol=TCP -uroot -h127.0.0.1 --batch --skip-column-names helpdesk'
OLD = "006_draft_evidence"


def names(raw):
    tables = set(raw.splitlines()) - {"alembic_version"}
    if not {"tickets", "users", "receipts"} <= tables or not all(
        re.fullmatch("[a-z_]+", s) for s in tables
    ):
        raise ValueError("Unexpected table list")
    return sorted(tables)


def parse(tables, output):
    results = {}
    for line in output.splitlines():
        name, value = line.split("\t")
        name = name.removeprefix("helpdesk.")
        if name in results:
            raise ValueError("Duplicate table")
        results[name] = int(value)
    if set(results) != set(tables) or len(output.splitlines()) != len(tables):
        raise ValueError("Incomplete table check")
    return results


def check(expected, observed):
    if not expected or expected != observed:
        raise ValueError("Business tables differ")


def create_one(url, password):
    with httpx.Client(base_url=url, trust_env=False, timeout=30) as client:
        response = client.post(
            "/auth/login", json={"username": "r00000", "password": password}
        )
        response.raise_for_status()
        client.headers["Authorization"] = "Bearer " + response.json()["access_token"]
        draft = client.post(
            "/drafts",
            json={"title": "恢复探针", "description": "旧库的确认需要在升级后重放。"},
        )
        draft.raise_for_status()
        did = draft.json()["id"]
        created = client.post(
            "/drafts/" + did + "/confirm",
            json={"expected_version": 1},
            headers={"Idempotency-Key": "pre-upgrade"},
        )
        if created.status_code != 201:
            raise RuntimeError("Missing pre-upgrade receipt")
        return did, created.json()["id"]


# Run the candidate store against the upgraded schema, including an old receipt.
SMOKE = """
import os,sys
from helpdesk.store import Store
from helpdesk.queue_counts import differences
s=Store(os.environ['DATABASE_URL'],initialize=False)
if not s.ready():
    raise ValueError("Not ready")
ticket,new=s.confirm_draft('r00000',sys.argv[1],1,'pre-upgrade')
found,route=s.find_manuals('r00000','A100 E1000')
if new or ticket['id']!=sys.argv[2] or found[0]['id']!='guide00000' or route!='lexical':
    raise ValueError("Replay or index check failed")
with s.engine.connect() as db:
    if differences(db):
        raise ValueError("Summary drift")
s.engine.dispose()
"""


# Run the archived old store with the restored data and a non-migration login.
RESTORED = """
import os,sys
from helpdesk.store import DomainError,Store
s=Store(os.environ['DATABASE_URL'],initialize=False)
if not s.ready() or s.get_ticket("r00000",sys.argv[2])["source_draft_id"] != sys.argv[1]:
    raise RuntimeError("Restored receipt is not readable")
try:
    s.get_ticket("r00002",sys.argv[2])
except DomainError as err:
    if err.status_code!=404:
        raise
else:
    raise RuntimeError("Unexpected peer ticket access after restoring")
ticket,created=s.confirm_draft("r00000",sys.argv[1],1,"pre-upgrade")
if created or ticket["id"]!=sys.argv[2]:
    raise RuntimeError("Restored replay did not recover the same ticket")
s.engine.dispose()
"""


def plan_report(before, after):
    def summarize(group):
        if not group or any(
            item["returned"] < 0 or not item["operators"] for item in group
        ):
            raise ValueError("Missing diagnostic query")
        return {
            "selected_statements": len(group),
            "tables": sorted({t for r in group for t in r["tables"]}),
            "rows_returned_to_driver": sum(r["returned"] for r in group),
            "largest_iterator_per_loop": max(
                node["rows"] for item in group for node in item["operators"]
            ),
        }

    return {
        kind: {"before": summarize(before[kind]), "after": summarize(after[kind])}
        for kind in ("summary", "exact", "generic")
    }


def compare_reads(before, after):
    result = {}
    for k in ("exact", "generic", "summary"):
        a, b = before[k], after[k]
        if len(a) != 20 or [p[1] for p in a] != [p[1] for p in b]:
            raise ValueError("Sequential read result mismatch: " + k)

        def stats(items):
            times = sorted(t for t, _ in items)
            return {"p50_ms": times[9], "p95_ms": times[18], "max_ms": times[19]}

        result[k] = {"paired": len(a), "before": stats(a), "after": stats(b)}
    return result


def main():
    from benchmark import BASE, ROOT, project
    from benchmarks.fixtures import SIZES, seed, sql
    from integration import await_ready, docker, provision
    from stack_check import api_url, stack

    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--scale", choices=list(SIZES), default="standard")
    cli.add_argument("--output", type=Path, required=True)
    options = cli.parse_args()
    options.output.mkdir(parents=True, exist_ok=False)
    info = {
        "from": BASE,
        "revision": subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True
        ).strip(),
        "synthetic": True,
        "scale": options.scale,
        "source_schema": OLD,
        "writers_paused": True,
    }

    def timed(name, fn, *args):
        t = time.monotonic()
        value = fn(*args)
        info[name] = round(time.monotonic() - t, 3)
        print(name, info[name], flush=True)
        return value

    with (
        project(True) as old,
        stack(old) as (compose, _),
        tempfile.TemporaryFile() as snapshot,
    ):
        source = compose("ps", "-q", "db")
        if not re.fullmatch("[0-9a-f]{64}", source):
            raise RuntimeError("Expected one isolated MySQL service")
        pw = timed("seed_s", seed, compose, options.scale)
        did, tid = create_one(api_url(compose), pw)
        compose("stop", "api", "worker")
        if sql(compose, "SELECT version_num FROM alembic_version;") != OLD:
            raise RuntimeError("Unexpected old revision")

        def probe(candidate):
            mounts = []
            if candidate:
                for path in ("main.py", "helpdesk", "migrations"):
                    mounts += ["-v", f"{ROOT}/" + path + ":/app/" + path + ":ro"]
            command = (ROOT / "scripts" / "read_window.py").read_text()
            return json.loads(
                compose(
                    "run",
                    "--rm",
                    "--no-deps",
                    "-T",
                    *mounts,
                    "api",
                    "python",
                    "-c",
                    command,
                    "--disposable",
                    stdin=pw + "\n",
                    timeout=1800,
                )
            )

        baseline = timed("baseline_reads_s", probe, False)
        tables = names(sql(compose, "SHOW TABLES;"))
        query = "CHECKSUM TABLE " + ",".join(tables) + " EXTENDED;"
        expected = parse(tables, sql(compose, query))
        counts_query = "SELECT (SELECT count(*) FROM tickets),(SELECT count(*) FROM ticket_events),(SELECT count(*) FROM documents),(SELECT count(*) FROM receipts);"
        expected_counts = sql(compose, counts_query)
        info["source_rows"] = dict(
            zip(
                ("tickets", "events", "manuals", "receipts"),
                map(int, expected_counts.split()),
                strict=True,
            )
        )

        def dump():
            subprocess.run(
                [
                    "docker",
                    "exec",
                    source,
                    "sh",
                    "-ec",
                    'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" mysqldump -uroot --single-transaction --quick --hex-blob --no-tablespaces --set-gtid-purged=OFF helpdesk',
                ],
                stdout=snapshot,
                check=True,
                timeout=1800,
            )

        timed("dump_s", dump)
        info["dump_bytes"] = os.fstat(snapshot.fileno()).st_size
        snapshot.seek(0)

        def migrate(*args):
            return compose(
                "run",
                "--no-deps",
                "--rm",
                "-T",
                "-v",
                f"{ROOT}/migrations:/app/migrations:ro",
                "-v",
                f"{ROOT}/helpdesk:/app/helpdesk:ro",
                "migrate",
                *args,
                timeout=1800,
            )

        timed("upgrade_s", migrate, "alembic", "upgrade", "head")
        migrate("alembic", "check")
        info["target_schema"] = sql(compose, "SELECT version_num FROM alembic_version;")
        timed("probe_s", migrate, "python", "-c", SMOKE, did, tid)
        candidate = timed("candidate_reads_s", probe, True)
        info["sequential"] = compare_reads(baseline, candidate)
        info["plans"] = plan_report(baseline["plans"], candidate["plans"])
        (options.output / "sequential.json").write_text(
            json.dumps(
                {"before": baseline, "after": candidate}, indent=2, sort_keys=True
            )
            + "\n"
        )
        check(expected, parse(tables, sql(compose, query)))
        info["upgraded_tables_matched"] = len(tables)
        info["postings"] = int(sql(compose, "SELECT COUNT(*) FROM manual_postings;"))
        info["queue_buckets"] = int(sql(compose, "SELECT COUNT(*) FROM ticket_counts;"))

        # New engine and data volume. Restore never writes to the primary.
        with ExitStack() as cleanup:
            restored_secret = secrets.token_hex(24)
            target, endpoint = provision(
                cleanup,
                MYSQL,
                3306,
                {
                    "MYSQL_ROOT_PASSWORD": secrets.token_hex(24),
                    "MYSQL_DATABASE": "helpdesk",
                    "MYSQL_USER": "restore_check",
                    "MYSQL_PASSWORD": restored_secret,
                },
            )
            if source == target:
                raise RuntimeError("Expected independent target")
            await_ready(target, "sh", "-ec", ROOT_SQL + ' -e "SELECT 1"')

            def restore():
                subprocess.run(
                    ["docker", "exec", "-i", target, "sh", "-ec", ROOT_SQL],
                    stdin=snapshot,
                    stdout=subprocess.DEVNULL,
                    check=True,
                    timeout=1800,
                )

            timed("restore_s", restore)

            def restored(statement):
                return docker(
                    "exec",
                    target,
                    "sh",
                    "-ec",
                    ROOT_SQL + ' -e "$1"',
                    "mysql",
                    statement,
                    timeout=900,
                )

            if (
                restored("SELECT version_num FROM alembic_version;") != OLD
                or restored(counts_query) != expected_counts
            ):
                raise RuntimeError("Restored schema or counts mismatch")
            check(expected, parse(tables, restored(query)))
            restored(
                "REVOKE ALL PRIVILEGES ON helpdesk.* FROM 'restore_check'@'%'; "
                "GRANT SELECT, INSERT, UPDATE ON helpdesk.* TO 'restore_check'@'%';"
            )
            timed(
                "rollback_probe_s",
                lambda: subprocess.run(
                    [sys.executable, "-c", RESTORED, did, tid],
                    cwd=old,
                    env={
                        "PATH": os.environ["PATH"],
                        "HOME": str(old),
                        "PYTHONDONTWRITEBYTECODE": "1",
                        "PYTHON_DOTENV_DISABLED": "1",
                        "APP_ENV": "production",
                        "DATABASE_URL": f"mysql+pymysql://restore_check:{restored_secret}@{endpoint}/helpdesk?charset=utf8mb4",
                    },
                    check=True,
                    timeout=90,
                ),
            )
            if restored(counts_query) != expected_counts:
                raise RuntimeError("Restored replay created unexpected data")
            info["rollback_read_and_replay"] = True
            info["rollback_peer_denied"] = True
            info["restored_tables_matched"] = len(tables)
            info["replay_after_upgrade"] = True
    (options.output / "summary.json").write_text(
        json.dumps(info, indent=2, sort_keys=True) + "\n"
    )
    print(json.dumps(info), flush=True)


if __name__ == "__main__":
    main()
