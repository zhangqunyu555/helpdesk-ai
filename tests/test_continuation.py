import copy

import pytest

from scripts.benchmarks.scenarios import PRODUCTS
from scripts.continuation import audit, order, report


def sample():
    result = []
    for i, p in enumerate(PRODUCTS[:2]):
        actions = {}
        for key in order(i):
            success = key in {"resume", "profile", "retype"}
            refused = key == "revoked"
            area = p.site if key != "profile" else f"B{i + 100}"
            actions[key] = {
                "action": key,
                "status": 409 if refused else 200,
                "error": "MEMORY_CHANGED" if refused else None,
                "ms": 2,
                "calls": 0 if refused else 1,
                "tokens": 0 if refused else 10,
                "asked": not success and not refused,
                "device_in_prompt": key in {"first", "resume", "profile", "retype"},
                "area_in_prompt": key == "profile",
                "draft": {
                    "id": f"{p.device}-{key}",
                    "description": f"{p.device}在{area}，{p.symptom}",
                }
                if success
                else None,
            }
        result.append(
            {"device": p.device, "saved": True, "actions": list(actions.values())}
        )
    return result


def test_control_does_not_inherit_memory_and_denominators_include_failed_turns():
    rows = sample()
    assert order(0).index("resume") < order(0).index("plain")
    assert order(1).index("resume") > order(1).index("plain")
    assert order(0).index("profile") > order(0).index("unselected")
    assert order(1).index("profile") < order(1).index("unselected")
    summary = report(rows)
    assert summary["resume"]["complete"] == summary["profile"]["complete"] == 2
    assert summary["plain"]["complete"] == 0
    assert summary["unselected"]["asked"] == 2
    assert summary["revoked"]["refused_without_call"] == 2
    actions = {s["action"]: s for s in rows[0]["actions"]}
    actions["resume"]["draft"]["description"] = "缺失关键事实"
    assert report(rows)["resume"]["complete"] == 1
    rows[0]["saved"] = False
    actions["resume"].clear()
    actions["resume"].update(action="resume", skipped=True)
    assert report(rows)["resume"]["sent"] == 1
    assert report(rows)["resume"]["planned"] == 2


def test_reconcile_sql_and_exact_calls_and_guard_unselected_context():
    rows = sample()
    summary = {
        "cases": 2,
        "sql": {"drafts": 6, "receipts": 6, "tickets": 0, "live": 0},
        "groups": report(rows),
        "proxy": {"accepted": 12, "failed": 0, "limited": 0, "active": 0},
        "usage": {"input": 100, "output": 20, "reported": 12, "unreported": 0},
    }
    audit(rows, summary)
    for field in ("drafts", "receipts", "tickets", "live"):
        changed = copy.deepcopy(summary)
        changed["sql"][field] += 1
        with pytest.raises(ValueError):
            audit(rows, changed)
    for action, field in (
        ("revoked", "calls"),
        ("plain", "device_in_prompt"),
        ("unselected", "area_in_prompt"),
    ):
        altered = copy.deepcopy(rows)
        row = next(s for s in altered[0]["actions"] if s["action"] == action)
        row[field] = 1
        with pytest.raises(ValueError):
            audit(altered, summary)
    with pytest.raises(ValueError):
        audit(rows[::-1], summary)
    with pytest.raises(ValueError):
        audit(rows, {**summary, "cases": 3})
