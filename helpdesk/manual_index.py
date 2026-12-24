"""Lexical index v1. Keep in sync with the pinned window semantics in migration 008.

Each posting is a distinct token in one immutable manual version. Bit zero
marks a title hit. Bits 1..42 record all complete overlapping text windows.
Authorization is part of both SQL reads. We never infer access from the index.
"""

import argparse
import hashlib
from collections import defaultdict

from sqlalchemy import and_, create_engine, delete, insert, or_, select, tuple_

from helpdesk.config import database_target
from helpdesk.errors import DomainError
from helpdesk.retrieval import (
    priority,
    query_terms,
    rank_manuals,
    terms,
    window_count,
    windows,
)
from helpdesk.schema import documents as docs
from helpdesk.schema import manual_postings as postings

MAX_HITS = 100_000
BATCH = 1500


def _key(word):
    # Fixed width for unbounded device identifiers; this is not an access control.
    return hashlib.sha256(word.encode()).digest()


def _rows(doc_id, version, title, text):
    masks = defaultdict(int)
    for word, _, _ in terms(title):
        masks[word] = 1
    count = window_count(text)
    if count > 62:
        raise ValueError("Document exceeds the indexing window limit")
    for word, start, end in terms(text):
        for i in windows(start, end, count):
            masks[word] |= 2 << i
    for word, mask in masks.items():
        yield {
            "term": _key(word),
            "doc_id": doc_id,
            "version": version,
            "windows": mask,
        }


def write(connection, doc_id, version, title, text):
    batch = []
    for row in _rows(doc_id, version, title, text):
        batch.append(row)
        if len(batch) == BATCH:
            connection.execute(insert(postings), batch)
            batch = []
    if batch:
        connection.execute(insert(postings), batch)


def backfill(conn):
    """Read bounded pages, combining short manuals into bulk INSERTs."""
    last = None
    batch = []
    while True:
        query = (
            select(docs.c.id, docs.c.version, docs.c.title, docs.c.text)
            .where(docs.c.is_current.is_(True))
            .order_by(docs.c.id)
            .limit(100)
        )
        if last is not None:
            query = query.where(docs.c.id > last)
        page = conn.execute(query).all()
        if not page:
            break
        for record in page:
            for row in _rows(*record):
                batch.append(row)
                if len(batch) == BATCH:
                    conn.execute(insert(postings), batch)
                    batch = []
        last = page[-1].id
    if batch:
        conn.execute(insert(postings), batch)


def rebuild(conn):
    conn.execute(delete(postings))
    backfill(conn)


def _score(matches, ids, codes):
    title = set()
    slots = defaultdict(set)
    for word, flags in matches:
        if flags & 1:
            title.add(word)
        flags >>= 1
        while flags:
            bit = flags & -flags
            slots[bit].add(word)
            flags ^= bit
    return max(
        (priority(title, hit, ids, codes) for hit in slots.values()),
        default=priority(title, set(), ids, codes),
    )


def search(session, team, query):
    want, ids, codes = query_terms(query)
    if not want:
        return []
    by_key = {_key(word): word for word in want}
    d, p = docs.c, postings.c
    visible = and_(d.is_current.is_(True), or_(d.team_id == team, d.team_id.is_(None)))
    query_hits = (
        select(p.term, p.doc_id, p.version, p.windows)
        .join(docs, and_(p.doc_id == d.id, p.version == d.version))
        .where(visible, p.term.in_(by_key.keys()))
        .limit(MAX_HITS + 1)
    )
    matches = defaultdict(list)
    for i, (token, doc_id, version, mask) in enumerate(session.execute(query_hits)):
        if i == MAX_HITS:
            raise DomainError(422, "SEARCH_TOO_BROAD")
        matches[doc_id, version].append((by_key[token], mask))
    ranked = sorted(matches)
    ranked.sort(key=lambda pair: _score(matches[pair], ids, codes), reverse=True)
    # A window made entirely of a clipped identifier can yield no excerpt.
    # Read the next candidates only when the first three did not yield three.
    found = []
    for offset in range(0, len(ranked), 3):
        chosen = ranked[offset : offset + 3]
        rows = (
            session.execute(
                select(d.id, d.version, d.title, d.text).where(
                    visible, tuple_(d.id, d.version).in_(chosen)
                )
            )
            .mappings()
            .all()
        )
        if len(rows) != len(chosen):
            raise DomainError(409, "SOURCE_CHANGED")
        found.extend(rank_manuals(rows, query))
        if len(found) >= 3:
            break
    return found[:3]


def main():
    cli = argparse.ArgumentParser(
        description="Rebuild live manual postings after a bulk import with all writers stopped."
    )
    cli.add_argument("--rebuild-offline", required=True, action="store_true")
    cli.parse_args()
    engine = create_engine(database_target(), hide_parameters=True)
    try:
        with engine.begin() as conn:
            rebuild(conn)
        print("Rebuilt the current manual index.")
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
