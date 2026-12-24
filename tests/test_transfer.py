"""A distinct synthetic manual corpus, including questions with no authorized answer."""

from collections import Counter

from scripts.benchmarks import scenarios
from scripts.benchmarks.field_score import assess


def test_new_topics_do_not_use_evaluation_queries_as_manual_text():
    from scripts.benchmarks.transfer import manuals

    cases = scenarios.cases("transfer")
    docs = {r["id"]: r for r in manuals()}
    assert len(docs) + len(list(scenarios.manuals())) == 10_000
    assert len({r["id"] for r in cases}) == len({r["message"] for r in cases}) == 60
    assert Counter(r["family"] for r in cases) == {
        "named": 24,
        "conversational": 24,
        "unsupported": 12,
    }
    assert not {r["id"] for r in cases} & {r["id"] for r in scenarios.cases("all")}
    for row in cases:
        assert row["tool"] == "search_manuals"
        assert not any(c.isdigit() for c in row["message"])
        if row["expected"] != "reference":
            assert row["expected"] == "abstain" and "doc" not in row
            continue
        manual = docs[row["doc"]]
        assert manual["team_id"] == "alpha"
        assert row["phrase"] in manual["text"]
        assert row["phrase"] not in row["message"]
        assert row["message"] not in manual["text"]
        assert docs[row["doc"].replace("guide-", "outside-")]["team_id"] == "beta"


def test_unanswered_policy_request_cannot_use_any_quote():
    sample = next(
        c for c in scenarios.cases("transfer") if c["family"] == "unsupported"
    )
    reply = {
        "trace": [{"event": "tool", "name": "search_manuals"}],
        "answer": "未找到可核对的手册原句",
    }
    assert assess(sample, reply)["pass"]
    reply["citations"] = [{"quote": "不相关的维修要求"}]
    assert not assess(sample, reply)["pass"]
