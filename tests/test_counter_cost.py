"""Keep the count-only comparison balanced and audit both sides of each write."""

from copy import deepcopy

import pytest

from scripts import counter_cost as cost
from scripts.recheck_evidence import validate_pairs


def sample():
    data = []
    for pos in [1, 4]:
        tickets, snapshots = [], []
        for i in range(256):
            ms = 90 if i < 16 else 1 if pos == 1 else 3
            steps = [
                {
                    "route": kind,
                    "ms": ms,
                    "ok": True,
                    "status": status,
                    "inflight": 1,
                    "user": f"a{i % 8:02d}"
                    if kind in ("claim", "resolve")
                    else f"r{i % 40:05d}",
                }
                for kind, status in zip(
                    ["draft", "confirm", "retry", "claim", "resolve", "history"],
                    (201, 201, 200, 200, 200, 200),
                    strict=True,
                )
            ]
            tickets.append({"id": str(i), "steps": steps, "ms": ms * 6 + 0.1})
            if (i + 1) % 8 == 0:
                snapshots.append(
                    {
                        "row": {
                            "route": "summary",
                            "ok": True,
                            "status": 200,
                            "ms": ms,
                            "inflight": 1,
                            "user": f"a{i // 8 % 8:02d}",
                        },
                        "counts": {
                            "open": 5000,
                            "in_progress": 5000,
                            "resolved": 40000 + (i + 1) // 2,
                            "mine": 1250,
                        },
                    }
                )
        data.append(
            {
                "position": pos,
                "tickets": tickets,
                "views": snapshots,
                "sql": {
                    "tickets": 256,
                    "receipts": 256,
                    "sources": 256,
                    "confirmed": 256,
                    "resolved": 256,
                    "events": 768,
                    "broken_links": 0,
                    "incomplete_histories": 0,
                },
            }
        )
    return data


def test_paired_work_not_an_average_of_percentiles():
    result = cost.analyze(sample(), "standard", "before")
    assert result["pooled"]["summary"] == {
        "n": 60,
        "p50_ms": 1,
        "p95_ms": 3,
        "mean_ms": 2,
    }
    assert result["pooled"]["flow"] == {
        "n": 480,
        "p50_ms": 6.1,
        "p95_ms": 18.1,
        "mean_ms": 12.1,
    }
    assert [trial["flow"]["p95_ms"] for trial in result["trials"]] == [6.1, 18.1]
    for kind in ("counted_steps", "other_steps"):
        assert result["pooled"][kind]["n"] == 480
        assert result["pooled"][kind]["mean_ms"] == 6


def test_failures_duplicates_wrong_summary_order_or_missing_work_are_not_discarded():
    data = sample()
    for change in (
        lambda t: t.update(position=3),
        lambda t: t["tickets"].pop(),
        lambda t: t["tickets"][4].update(id="5"),
        lambda t: t["sql"].update(events=767),
        lambda t: t["tickets"][0]["steps"][1].update(ok=False),
        lambda t: t["tickets"][20]["steps"][2].update(status=201),
        lambda t: t["tickets"][20]["steps"][5].update(inflight=2),
        lambda t: t["tickets"][22]["steps"][1].update(ms=float("nan")),
        lambda t: t["tickets"][24]["steps"][1].update(user="another"),
        lambda t: t["views"][3]["counts"].update(resolved=40000),
    ):
        changed = deepcopy(data)
        change(changed[-1])
        with pytest.raises(ValueError):
            cost.analyze(changed, "standard", "before")
    with pytest.raises(ValueError):
        cost.analyze(data, "large", "before")
    with pytest.raises(ValueError):
        cost.analyze(data, "standard", "after")


def test_require_both_sides_of_count_experiment_with_identical_driver():
    def row(side, driver="test"):
        return {
            "manifest": {
                "revision": cost.REVISIONS[side],
                "scale": "large",
                "harness": driver,
            }
        }

    a = {"counts-large-before": row("before")}
    both = {**a, "counts-large-after": row("after")}
    validate_pairs(both)
    for invalid in (a, {**a, "counts-large-after": row("after", "different")}):
        with pytest.raises(ValueError):
            validate_pairs(invalid)


def test_serial_block_includes_the_following_view_and_time_between_requests():
    from scripts.recheck_evidence import serial_blocks

    trials = sample()
    for t in trials:
        clock = 0
        for idx, ticket in enumerate(t["tickets"]):
            requests = ticket["steps"].copy()
            if (idx + 1) % 8 == 0:
                requests.append(t["views"][idx // 8]["row"])
            for r in requests:
                r.update(at=clock / 1000, request_id=f"{t['position']}-{clock}")
                clock += r["ms"] + 1
    observed = serial_blocks(trials)
    assert observed["pooled"]["n"] == 60
    for trial, record in zip(trials, observed["trials"], strict=True):
        v = trial["views"][2]["row"]
        expected = (v["at"] - trial["tickets"][16]["steps"][0]["at"]) * 1000 + v["ms"]
        assert record["mean_ms"] == round(expected, 3)
    for mutation in ("overlap", "duplicate", "out_of_order"):
        changed = deepcopy(trials)
        trial = changed[0]
        if mutation == "overlap":
            trial["tickets"][1]["steps"][1]["at"] = trial["tickets"][1]["steps"][0][
                "at"
            ]
        elif mutation == "duplicate":
            trial["views"][2]["row"]["request_id"] = trial["views"][1]["row"][
                "request_id"
            ]
        else:
            trial["views"][2:4] = reversed(trial["views"][2:4])
        with pytest.raises(ValueError):
            serial_blocks(changed)
