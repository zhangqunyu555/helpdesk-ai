"""Deterministic retrieval over already authorized manuals. Offsets refer to stored text."""

import re

LIMIT = 1500
STEP = 1200
# The lookahead allows overlapping Chinese character pairs. Do not split an
# alphanumeric identifier at the edge of a window (E7210 must not match E721).
WORDS = re.compile(r"[a-zA-Z0-9]+|(?=([\u4e00-\u9fff]{2}))")
IDENTIFIER = re.compile(r"(?=.*[0-9])(?=.*[A-Z])[A-Z0-9]+")


def terms(text):
    for match in WORDS.finditer(text):
        value = (match[1] or match[0]).upper()
        yield value, match.start(), match.start() + len(value)


def _best_excerpt(document, want, ids, codes):
    title = {word for word, _, _ in terms(document["title"])} & want
    body = document["text"]
    count = 1 + (max(0, len(body) - LIMIT) + STEP - 1) // STEP
    hits = [set() for _ in range(count)]
    for word, begin, end in terms(body):
        if word not in want:
            continue
        window = min(begin // STEP, count - 1)
        for slot in (window, window - 1):
            if slot >= 0 and end <= slot * STEP + LIMIT:
                hits[slot].add(word)

    def priority(slot):
        matched = title | hits[slot]
        return (
            len(matched & codes),
            len(matched & ids),
            len(matched),
            len(title),
            len(hits[slot] & codes),
            len(hits[slot]),
        )

    best = max(range(count), key=priority)
    score = priority(best)
    matches = title | hits[best]
    if not matches:
        return None
    start = best * STEP
    end = min(start + LIMIT, len(body))

    # A cut at either edge could invent a shorter code (XE721 or E7210 -> E721).
    # Shrink rather than extend, preserving the length budget and exact offsets.
    def split_token(i):
        return 0 < i < len(body) and bool(
            re.fullmatch(r"[A-Za-z0-9]{2}", body[i - 1 : i + 1])
        )

    while start < end and split_token(start):
        start += 1
    while end > start and split_token(end):
        end -= 1
    if start == end:
        return None
    ordered = sorted(matches, key=lambda s: (s not in codes, s not in ids, s))
    return score, {
        "type": "document",
        "id": document["id"],
        "version": document["version"],
        "title": document["title"],
        "excerpt": body[start:end],
        "excerpt_start": start,
        "excerpt_end": end,
        "matched_terms": ordered[:8],
    }


def rank_manuals(documents, query):
    """Prefer exact error codes, then other device identifiers and local overlap."""
    want = {word for word, _, _ in terms(query)}
    if not want:
        return []
    ids = {word for word in want if IDENTIFIER.fullmatch(word)}
    codes = {word for word in ids if re.fullmatch(r"(?:E|ERR)\d+", word)}
    ranked = []
    for doc in documents:
        match = _best_excerpt(doc, want, ids, codes)
        if match:
            ranked.append(match)
    ranked.sort(key=lambda item: str(item[1]["id"]))
    ranked.sort(key=lambda item: item[0], reverse=True)
    return [source for _, source in ranked[:3]]
