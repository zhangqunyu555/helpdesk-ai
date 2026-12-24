import copy

import pytest

from scripts.draft_replay import summarize


def rows():
    output = []
    for path in ("repeat", "overlap"):
        for i in range(8):
            did = f"{len(output):032x}"
            outcomes = [
                {
                    "status": 200,
                    "draft_id": did,
                    "facts": True,
                    "ms": 11,
                    "saved_version": None,
                }
            ]
            if path == "overlap":
                outcomes.append(
                    {
                        "status": 409,
                        "draft_id": None,
                        "facts": False,
                        "reason": "GENERATION_IN_PROGRESS",
                        "wait": "1",
                        "ms": 5,
                        "saved_version": None,
                    }
                )
            else:
                outcomes.append(dict(outcomes[0], saved_version=1))
            output.append(
                {
                    "path": path,
                    "user": i,
                    "requests": outcomes,
                    "receipt": {"status": 200, "draft_id": did, "version": 1},
                    "accepted": 1,
                }
            )
    return output


def test_a_busy_reply_only_completes_when_the_draft_is_recoverable():
    sample = rows()
    info = summarize(sample)
    assert info["overlap"]["complete"] == info["repeat"]["complete"] == 8
    assert info["overlap"]["busy"] == 8
    assert info["repeat"]["recovered"] == 8
    sample[-1]["receipt"] = {"status": 404, "draft_id": None, "version": None}
    assert summarize(sample)["overlap"]["complete"] == 7
    sample[0]["requests"][1]["draft_id"] = "f" * 32
    assert summarize(sample)["repeat"]["duplicates"] == 1
    assert summarize(sample)["repeat"]["complete"] == 7


def test_source_facts_and_full_roster_matter():
    sample = rows()
    sample[0]["requests"][0]["facts"] = False
    assert summarize(sample)["repeat"]["complete"] == 7
    with pytest.raises(ValueError):
        summarize(sample[:-1])
    sample[-1] = copy.deepcopy(sample[-2])
    with pytest.raises(ValueError):
        summarize(sample)
