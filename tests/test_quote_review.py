"""The reviewer must never see the retrieval position or the expected label."""

from collections import Counter

import pytest
from pydantic import ValidationError

from scripts.quote_review import Verdict, contrasts, payload, selected, summarize


def sample():
    return [
        {
            **item,
            "supported": item["expected"],
            "ms": i + 1,
            "provider": [{"status": 200, "ms": 0.5, "input": 200, "output": 13}],
        }
        for i, item in enumerate(contrasts())
    ]


def test_pairs_hold_the_question_fixed_and_hide_the_answer_key():
    items = contrasts()
    assert len(items) == len({r["id"] for r in items}) == 40
    assert len({r["message"] for r in items}) == 20
    for question in {r["message"] for r in items}:
        pair = [r for r in items if r["message"] == question]
        assert Counter(r["expected"] for r in pair) == {True: 1, False: 1}
        assert pair[0]["quote"] != pair[1]["quote"]
    for r in items:
        assert payload(r) == {
            "question": r["message"],
            "title": r["title"],
            "quote": r["quote"],
        }


def test_historical_subset_retains_the_same_rule_for_correct_and_wrong_quotes():
    q = {"id": "q1", "message": "报修时记录什么？"}
    top = {"id": "X", "title": "滑鼠", "excerpt": "请记录编号。", "version": 1}
    other = {"id": "Y", "title": "读卡器", "excerpt": "请记录指示灯。", "version": 1}
    ref = {
        "source_id": "X",
        "version": 1,
        "source_type": "document",
        "quote": "请记录编号。",
    }
    result = {"sources": [top, other], "citations": [ref]}
    row = {"result": result, "checks": {"grounded": True}}
    assert selected(q, row) is None
    result["sources"].reverse()
    match = selected(q, row)
    assert match["rank"] == 2 and match["expected"]
    row["checks"]["grounded"] = False
    assert not selected(q, row)["expected"]
    ref["quote"] = "另一个句子。"
    with pytest.raises(ValueError):
        selected(q, row)


def test_only_a_strict_decision_is_accepted():
    assert not Verdict(supported=False).supported
    for obj in [
        {"supported": 1},
        {"supported": "false"},
        {"supported": True, "id": "x"},
    ]:
        with pytest.raises(ValidationError):
            Verdict(**obj)


def test_account_for_every_prediction_even_when_the_reviewer_changes_nothing():
    items = sample()
    stats = summarize(items)
    assert stats["retained"] == stats["blocked"] == 20
    assert stats["missed"] == stats["wrong_kept"] == 0
    assert stats["p95_ms"] == 38 and stats["tokens"] == 8520
    for i in (0, 1):
        items[i]["supported"] = not items[i]["expected"]
    stats = summarize(items)
    assert stats["missed"] == stats["wrong_kept"] == 1
    assert stats["retained"] == stats["blocked"] == 19


@pytest.mark.parametrize("field,bad", [("input", None), ("status", 503), ("ms", -3)])
def test_reject_incomplete_or_inconsistent_metering(field, bad):
    rows = sample()
    rows[-1]["provider"][0][field] = bad
    with pytest.raises(ValueError):
        summarize(rows)
