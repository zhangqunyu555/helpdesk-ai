"""A vector hit is a hint. Only current, authorized SQL text may become evidence."""

import hashlib
import re
from dataclasses import dataclass

from sqlalchemy import or_, select, tuple_

from helpdesk.schema import documents


@dataclass(frozen=True)
class Candidate:
    identifier: str
    version: int
    start: int
    stop: int
    fingerprint: str
    score: float


def section_digest(title, text):
    return hashlib.sha256((title + "\0" + text).encode()).hexdigest()


def sections(text):
    for offset in range(0, len(text), 240):
        start, stop = offset, min(offset + 320, len(text))
        # Never create a partial identifier at an excerpt boundary.
        while 0 < start < stop and re.fullmatch(
            r"[a-zA-Z0-9]{2}", text[start - 1 : start + 1]
        ):
            start += 1
        while start < stop < len(text) and re.fullmatch(
            r"[a-zA-Z0-9]{2}", text[stop - 1 : stop + 1]
        ):
            stop -= 1
        if start < stop and text[start:stop].strip():
            yield start, stop
        if offset + 320 >= len(text):
            break


def merge(session, team, lexical, suggestions):
    """Score normalized vector hits with a small bonus for a lexical match."""
    d = documents.c
    suggestions = suggestions[:12]
    keys = {(s.identifier, s.version) for s in suggestions}
    if not keys:
        return lexical
    query = select(d.id, d.version, d.title, d.text).where(
        d.is_current.is_(True),
        or_(d.team_id == team, d.team_id.is_(None)),
        tuple_(d.id, d.version).in_(sorted(keys)),
    )
    live = {(row.id, row.version): row for row in session.execute(query)}
    ranks = {(s["id"], s["version"]): i for i, s in enumerate(lexical, 1)}
    results = {}
    scores = {}
    for hit in suggestions:
        key = (hit.identifier, hit.version)
        row = live.get(key)
        if (
            not row
            or not 0 <= hit.start < hit.stop <= len(row.text)
            or not 0.5 <= hit.score <= 1.00001
        ):
            continue
        excerpt = row.text[hit.start : hit.stop]
        if len(excerpt) > 320 or hit.fingerprint != section_digest(row.title, excerpt):
            continue
        score = hit.score + (0.02 / ranks[key] if key in ranks else 0)
        if key in scores and scores[key] >= score:
            continue
        scores[key] = score
        results[key] = {
            "type": "document",
            "id": row.id,
            "version": row.version,
            "title": row.title,
            "excerpt": excerpt,
            "excerpt_start": hit.start,
            "excerpt_end": hit.stop,
            "matched_terms": [],
            "retrieval": "semantic",
            "similarity": round(hit.score, 4),
        }
    dense = [results[key] for key in sorted(scores, key=lambda k: (-scores[k], k))]
    # Keep one lexical candidate for low-confidence semantic matches.
    other = [s for s in lexical if (s["id"], s["version"]) not in results]
    return (dense[:2] + other + dense[2:])[:3]
