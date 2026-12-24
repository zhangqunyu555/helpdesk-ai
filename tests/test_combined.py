"""Coexisting live model, publication, search and ticket workloads."""

import json

import pytest

from scripts.combined import assessment, incident, verify_window
from scripts.local_provider import Provider


def test_incidents_cover_both_teams_with_and_without_citations():
    tasks = [incident(i) for i in range(20)]
    assert len({t["device"] for t in tasks}) == 20
    assert {(int(t["requester"][-1]) % 2, t["lookup"]) for t in tasks} == {
        (0, True),
        (0, False),
        (1, True),
        (1, False),
    }
    for t in tasks:
        assert int(t["requester"][-1]) % 2 == int(t["manual"][-1]) % 2
        assert t["lookup"] == ("手册" in t["message"])


def test_http_200_alone_cannot_satisfy_combined_checks():
    task = incident(0)
    assert task["lookup"]
    row = {
        "status": 200,
        "text": task["message"],
        "readback": True,
        "refs": [
            {
                "source_id": task["manual"],
                "version": 1,
                "quote": "保留故障时间与设备编号。",
            }
        ],
    }
    assert assessment(task, row)["ok"]
    for change in (
        {"status": 503},
        {"text": task["device"]},
        {"readback": False},
        {"refs": []},
        {"refs": [dict(row["refs"][0], source_id="unrelated")]},
        {"refs": [dict(row["refs"][0], version=2)]},
        {"refs": [dict(row["refs"][0], quote="登记编号")]},
    ):
        assert not assessment(task, row | change)["ok"]
    assert not assessment(task, {"status": 503})["ok"]


def test_missing_or_relabelled_combined_requests_are_rejected():
    with pytest.raises(ValueError):
        verify_window({"ai": [], "imports": []}, 30)
    incomplete = {
        "ai": [{"i": 0, "status": 200, "ok": True}] * 2,
        "imports": [{"i": 0}],
    }
    with pytest.raises(ValueError):
        verify_window(incomplete, 30)


def test_capacity_proxy_sums_real_usage_late_and_marks_gaps():
    proxy = Provider(9000)
    proxy.record_usage(
        json.dumps({"usage": {"prompt_tokens": 13, "completion_tokens": 5}}).encode()
    )
    assert proxy.usage() == {"reported": 1, "unreported": 0, "input": 13, "output": 5}
    proxy.record_usage(b"{}")
    proxy.record_usage(b'{"usage":{"prompt_tokens":3,"completion_tokens":null}}')
    assert proxy.usage() == {"reported": 1, "unreported": 2, "input": 13, "output": 5}


def test_inconsistent_usage_and_wrong_load_settings_cannot_pass():
    from scripts.combined import check_meter

    entry = {
        "proxy": {
            "accepted": 4,
            "offered": 5,
            "limited": 1,
            "active": 0,
            "failed": 0,
            "peak": 2,
        },
        "model_usage": {"reported": 4, "unreported": 0, "input": 500, "output": 50},
        "provider_limit": 2,
    }
    check_meter(entry)
    for change in (
        {"proxy": {**entry["proxy"], "accepted": 5}},
        {"proxy": {**entry["proxy"], "active": 1}},
        {"model_usage": {**entry["model_usage"], "input": -1}},
        {"model_usage": {**entry["model_usage"], "reported": 3}},
        {"provider_limit": 1},
    ):
        with pytest.raises(ValueError):
            check_meter(entry | change)
