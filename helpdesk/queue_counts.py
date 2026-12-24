"""Exact queue summary maintained in the same transaction as the ticket.

Only assigned in-progress work needs an operator dimension. Split the other
buckets by the last hexadecimal digit of the ticket UUID to reduce contention.
"""

import argparse

from sqlalchemy import case, create_engine, delete, func, insert, select, update
from sqlalchemy.dialects.mysql import insert as mysql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from helpdesk.config import database_target
from helpdesk.errors import DomainError
from helpdesk.schema import ticket_counts as counts
from helpdesk.schema import tickets


def _key(ticket):
    agent = ticket["assignee_id"] if ticket["status"] == "in_progress" else None
    return ticket["team_id"], ticket["id"][-1:], ticket["status"], agent or ""


def apply(session, old, new):
    """A failed compare-and-set or replay never gets here. Lock buckets in key order."""
    after = _key(new)
    delta = {after: 1}
    if old is not None:
        before = _key(old)
        if before == after:
            return
        delta[before] = -1
    for key, amount in sorted(delta.items()):
        where = dict(zip(("team_id", "shard", "status", "agent"), key, strict=True))
        if amount == 1:
            if session.get_bind().dialect.name == "mysql":
                statement = (
                    mysql_insert(counts)
                    .values(**where, total=1)
                    .on_duplicate_key_update(total=counts.c.total + 1)
                )
            else:
                statement = (
                    sqlite_insert(counts)
                    .values(**where, total=1)
                    .on_conflict_do_update(
                        index_elements=list(counts.primary_key),
                        set_={"total": counts.c.total + 1},
                    )
                )
            session.execute(statement)
        else:
            changed = session.execute(
                update(counts)
                .filter_by(**where)
                .where(counts.c.total > 0)
                .values(total=counts.c.total - 1)
            )
            if changed.rowcount != 1:
                raise DomainError(503, "QUEUE_COUNTS_OUT_OF_SYNC")


def summary(session, team, uid):
    c = counts.c
    rows = session.execute(
        select(
            c.status,
            func.sum(c.total),
            func.sum(case((c.agent == uid, c.total), else_=0)),
        )
        .where(c.team_id == team)
        .group_by(c.status)
    )
    result = {"open": 0, "in_progress": 0, "resolved": 0, "mine": 0}
    for state, total, mine in rows:
        result[state] = int(total)
        if state == "in_progress":
            result["mine"] = int(mine)
    return result


def _actual():
    t = tickets.c
    shard = func.substr(t.id, -1)
    agent = case(
        (t.status == "in_progress", func.coalesce(t.assignee_id, "")), else_=""
    )
    return select(t.team_id, shard, t.status, agent, func.count()).group_by(
        t.team_id, shard, t.status, agent
    )


def differences(conn):
    expected = set(conn.execute(_actual()))
    observed = set(conn.execute(select(counts).where(counts.c.total != 0)))
    return expected.symmetric_difference(observed)


def rebuild(conn):
    """Offline backfill only. The caller must pause writers and own this transaction."""
    conn.execute(delete(counts))
    conn.execute(insert(counts).from_select(list(counts.columns), _actual()))


def main():
    parser = argparse.ArgumentParser(
        description="Audit ticket totals from a consistent SQL snapshot."
    )
    parser.add_argument(
        "--rebuild-offline",
        action="store_true",
        help="Stop API writers first. Requires the migration role.",
    )
    opts = parser.parse_args()
    engine = create_engine(database_target(), hide_parameters=True)
    try:
        with engine.begin() as conn:
            if opts.rebuild_offline:
                rebuild(conn)
            if differences(conn):
                raise SystemExit(
                    "Ticket counts differ. Inspect writers and retry the offline rebuild."
                )
        print("Ticket totals match the source rows.")
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
