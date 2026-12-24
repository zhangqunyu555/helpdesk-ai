"""Audit every measured request, including abstentions and failed model calls."""

import hashlib
import json
import random

import pytest

from scripts.benchmarks import scenarios
from scripts.benchmarks.field_score import assess, summary
from scripts.benchmarks.loopback import totals
from scripts.field_report import compare, verify


def sample(path, *, returned):
    path.mkdir()
    cases = scenarios.cases("dev")
    random.Random(42).shuffle(cases)
    cases = cases[:2]

    def save(name, item):
        (path / name).write_text(json.dumps(item))

    spec = {
        "app": {"guarded.py": "fake-file-digest"},
        "revision": "sample",
        "strategy": "single",
        "harness": {"scenarios.py": "test-hash"},
        "cohort_sha256": hashlib.sha256(
            json.dumps(cases, sort_keys=True).encode()
        ).hexdigest(),
        "mode": "local-model",
        "model_tag": "test",
        "count": 2,
        "seed": 42,
        "split": "dev",
        "encoder": None,
        "synthetic": True,
    }
    save("manifest.json", {"spec": spec, "started": "test-only"})
    save("cases.json", cases)
    rows = []
    for i, case in enumerate(cases):
        result = (
            {"answer": "请确认", "blocking_issues": ["请确认是否矛盾"]}
            if returned and i
            else {}
        )
        provider = [{"status": 200, "input": 100, "output": 18, "ms": 15}]
        rows.append(
            {
                "id": case["id"],
                "family": case["family"],
                "expected": case["expected"],
                "checks": assess(case, result),
                "ms": 100 if i else 301,
                "meter_settle_ms": 0.2,
                "error": None if result else "ai_generation_failed",
                "result": result,
                "provider": provider,
                "draft": False,
                "tools": [],
                **totals(provider),
            }
        )
    (path / "rows.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    save("summary.json", {**summary(rows), "writes": 0, "completed": "test-only"})
    return path


def test_pair_reconciles_usage_and_does_not_drop_failures(tmp_path):
    left = sample(tmp_path / "before", returned=False)
    right = sample(tmp_path / "after", returned=True)
    out = compare(left, right)
    assert out["pairs"] == {"both": 0, "only_before": 0, "only_after": 1, "neither": 1}
    assert out["before"]["all"]["observed_tokens"] == 236
    assert out["before"]["all"]["attempts"] == out["after"]["all"]["attempts"] == 2
    assert out["both_called"]["n"] == 2
    assert "请确认" not in json.dumps(out, ensure_ascii=False)
    spec = right / "manifest.json"
    spec.write_text(
        spec.read_text().replace('"model_tag": "test"', '"model_tag": "wrong"')
    )
    with pytest.raises(ValueError, match="model_tag"):
        compare(left, right)


@pytest.mark.parametrize(
    "fault", ["score", "quantity", "partial", "order", "meter", "case", "headline"]
)
def test_rejects_invalid_evidence(tmp_path, fault):
    run = sample(tmp_path / "data", returned=True)
    path = run / "rows.jsonl"
    arr = list(map(json.loads, path.read_text().splitlines()))
    if fault == "score":
        arr[0]["checks"]["pass"] = True
    elif fault == "quantity":
        arr[0]["tokens"] = 0
    elif fault == "partial":
        arr.pop()
    elif fault == "order":
        arr.reverse()
    elif fault == "meter":
        arr[0]["provider"].clear()
    elif fault == "case":
        e = run / "cases.json"
        e.write_text(e.read_text().replace("05-observed", "05-wrong"))
    else:
        e = run / "summary.json"
        e.write_text(e.read_text().replace('"attempts": 2', '"attempts": 22'))
    path.write_text("\n".join(map(json.dumps, arr)))
    with pytest.raises(ValueError):
        verify(run)


def test_separate_observed_extra_reads_from_unknown_error_traces(tmp_path):
    run = sample(tmp_path / "measured", returned=True)
    path = run / "rows.jsonl"
    rows = list(map(json.loads, path.read_text().splitlines()))
    cases = json.loads((run / "cases.json").read_bytes())
    assert rows[1]["checks"]["pass"]
    rows[1]["result"]["trace"] = [{"event": "tool", "name": "get_ticket"}]
    rows[1]["tools"] = ["get_ticket"]
    rows[1]["checks"] = assess(cases[1], rows[1]["result"])
    path.write_text("\n".join(map(json.dumps, rows)))
    (run / "summary.json").write_text(json.dumps({**summary(rows), "writes": 0}))
    _, _, report = verify(run)
    assert report["all"]["passed"] == 1
    assert report["read_scope"] == {
        "passed_without_extra_tools": 0,
        "unobservable": 1,
        "unexpected_tool_cases": [cases[1]["id"]],
        "otherwise_passed": 1,
    }
    assert report["usage_per_pass"] == 236
    assert (
        verify(sample(tmp_path / "none", returned=False))[2]["usage_per_pass"] is None
    )


def test_select_one_review_per_family_by_id_before_looking_at_outcome_or_order():
    from scripts.field_report import review_ids

    for split, n in (("holdout", 12), ("challenge", 8)):
        cohort = scenarios.cases(split)
        sample = review_ids(cohort)
        assert len(sample) == n
        assert set(sample) == {r["family"] for r in cohort}
        assert sample == review_ids(list(reversed(cohort)))
        assert sample == review_ids(
            [{"id": r["id"], "family": r["family"]} for r in cohort]
        )
    assert review_ids(scenarios.cases("holdout"))["denied"] == "28-denied"


def test_report_separates_missing_final_structure_and_unknown_error_class():
    from scripts.field_report import outcomes

    base = {
        "result": {},
        "error": "ai_generation_failed",
        "provider": [{"status": 200, "finish": ["stop"], "tool_names": []}],
        "meter_settle_ms": 0.1,
    }
    rows = [
        base,
        dict(
            base,
            provider=[
                {"status": 200, "finish": ["tool_calls"], "tool_names": ["DraftReply"]}
            ],
        ),
        dict(base, meter_settle_ms=800),
        dict(base, error=None, result={"answer": "ok"}),
        dict(base, error="ai_invalid_plan"),
    ]
    data = outcomes(rows, "single")
    assert data["ended_without_draft_reply_tool_on_error"] == 3
    assert data["finish_on_error"] == {"stop": 3, "tool_calls": 1}
    assert data["error_with_late_count"] == 1
    assert outcomes(rows, "guarded")["ended_without_draft_reply_tool_on_error"] is None


def test_titles_are_evaluated_independently_of_quoted_description_and_full_score():
    from scripts.field_report import title_facts

    cases = [
        {"id": str(i), "expected": "draft", "device": "M7", "cue": "断线|掉线"}
        for i in range(5)
    ] + [{"expected": "abstain", "id": "5"}]
    rows = [
        {
            "id": str(i),
            "result": {"draft": {"title": title, "description": "M7 断线"}}
            if title
            else {},
        }
        for i, title in enumerate(
            ["m7 掉线", "M78 断线", "M7 故障", "EM7 断线", None, "其它设备"]
        )
    ]
    assert title_facts(cases, rows) == {
        "requested": 5,
        "drafts": 4,
        "device_and_symptom": 1,
        "drafts_missing_either": ["1", "2", "3"],
    }


def test_grounding_funnel_separates_unobservable_from_missing_and_unused_evidence():
    from scripts.field_report import evidence_stages

    def row(**checks):
        return {
            "family": "semantic",
            "checks": {
                "grounded": False,
                "required_read": True,
                "returned": True,
                "evidence_at_1": False,
                "evidence_at_3": False,
                **checks,
            },
        }

    rows = [
        row(returned=False, required_read=False),
        row(required_read=False),
        row(),
        row(evidence_at_3=True),
        row(evidence_at_1=True, evidence_at_3=True, grounded=True),
        row(grounded=True),
        {"family": "unknown", "checks": {}},
    ]
    assert evidence_stages(rows) == {
        "semantic": {
            "unobservable": 1,
            "no_required_read": 1,
            "miss_at_3": 1,
            "hit_but_ungrounded": 1,
            "hit_and_grounded": 1,
            "grounded_beyond_3": 1,
        }
    }


def test_visible_unwanted_actions_count_only_observed_outputs():
    from scripts.field_report import exceptions

    def row(key, expected, *, refs=False, draft=False, tools=()):
        return {
            "id": key,
            "expected": expected,
            "tools": list(tools),
            "draft": draft,
            "result": {"citations": [{"quote": "x"}] if refs else []},
        }

    assert exceptions(
        [
            row("extra", "clarify", draft=True),
            row("wrong", "abstain", refs=True),
            row("good", "reference", refs=True),
            row("normal", "draft", draft=True),
            row("cancel", "cancel", tools=["search_manuals"]),
            row("error", "cancel"),
        ]
    ) == {
        "unwanted_drafts": ["extra"],
        "quoted_without_answer": ["wrong"],
        "visible_reads_on_cancel": ["cancel"],
    }


def test_role_score_distinguishes_a_device_label_from_a_site_containing_it():
    from scripts.field_report import dispatch_fields

    cases = [
        {"id": str(i), "device": "C112", "site": "南门", "expected": "draft"}
        for i in range(6)
    ]
    rows = [
        {
            "result": {
                "draft": {
                    "description": header + "\n\n报修人原文\n南门的 C112 设备坏了"
                }
            }
        }
        for header in (
            "设备 C112 · 地点 南门",
            "设备 c112 终端 · 地点 南门",
            "设备 C1120 · 地点 南门",
            "设备 南门 C112 · 地点 C112",
            "设备 C112 · 地点 南门 C112",
        )
    ]
    rows.append({"result": {}})
    assert dispatch_fields(cases, rows) == {
        "requested": 6,
        "drafts": 5,
        "exact": 1,
        "code_first_and_site": 2,
        "unmatched_drafts": ["2", "3", "4"],
    }
