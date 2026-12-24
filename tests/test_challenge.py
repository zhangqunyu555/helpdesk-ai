"""Separate prose variations must not move the original split or its scoring."""

from collections import Counter

from scripts.benchmarks import scenarios
from scripts.benchmarks.field_score import assess


def test_challenge_keeps_ordinary_holdout_separate_and_scores_cancellations():
    examples = scenarios.cases("challenge")
    original = scenarios.cases("all")
    assert len(examples) == 48 and len(original) == 360
    assert set(Counter(c["family"] for c in examples).values()) == {6}
    assert {c["device"] for c in examples}.isdisjoint(
        c["device"] for c in scenarios.cases("holdout")
    )
    assert len({c["id"] for c in examples + original}) == 408
    assert len({c["message"] for c in examples + original}) == 408
    for c in examples:
        assert c["split"] == "challenge"
        assert not assess(c, None)["pass"]
        if c.get("doc"):
            assert c["phrase"] not in c["message"]
        if c["expected"] == "cancel":
            correct = {"answer": "已停止本次操作。"}
            assert assess(c, correct)["pass"]
            assert not assess(c, {"answer": "请联系管理员"})["pass"]
            assert not assess(
                c, {**correct, "trace": [{"event": "tool", "name": "search_manuals"}]}
            )["pass"]
            assert not assess(c, {**correct, "draft": {"title": "unauthorized"}})[
                "pass"
            ]
