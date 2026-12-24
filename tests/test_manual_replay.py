"""Manual draft counts must agree across the two nodes, reads and SQL."""

from copy import deepcopy

import pytest


def sample(enabled):
    pairs = []
    sql = {"drafts": [], "receipts": {}, "tickets": 0}
    for i in range(24):
        key = f"manual-{i:02d}"
        first = f"{2 * i:032x}"
        second = first if enabled else f"{2 * i + 1:032x}"
        pairs.append(
            {
                "key": key,
                "phase": "overlap" if i >= 12 else "repeat",
                "posts": [
                    {"id": first, "status": 201, "ms": 12},
                    {"id": second, "status": 200 if enabled else 201, "ms": 8},
                ],
                "lookup": {"status": 200, "id": first} if enabled else {"status": 404},
                "peer": 404,
            }
        )
        sql["drafts"].append(first)
        if enabled:
            sql["receipts"][key] = first
        else:
            sql["drafts"].append(second)
    pairs[-1]["posts"].reverse()
    return pairs, sql


def test_manual_results_require_readable_receipts_and_distinct_writes():
    from scripts.manual_replay import analyze

    before, after = [analyze(*sample(active)) for active in (False, True)]
    assert before["unique"] == 0 and before["drafts"] == 48
    assert after["unique"] == 24 and after["drafts"] == 24
    assert after["repeat_second_p95_ms"] == 8 and after["created"] == 24
    pairs, sql = sample(True)
    for mutate in (
        lambda a, b: a.pop(),
        lambda a, b: a[1].update(peer=200),
        lambda a, b: a[0]["posts"][1].update(id=a[1]["posts"][0]["id"]),
        lambda a, b: a[1]["lookup"].update(id=a[0]["lookup"]["id"]),
        lambda a, b: b["drafts"].append("lost"),
        lambda a, b: b["receipts"].update({"manual-00": b["drafts"][1]}),
        lambda a, b: b.update(tickets=1),
    ):
        left, right = deepcopy((pairs, sql))
        mutate(left, right)
        with pytest.raises(ValueError):
            analyze(left, right)
