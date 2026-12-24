import asyncio
import json
from pathlib import Path

from helpdesk.evaluation import evaluate_case, load_cases, score_result, summarize
from helpdesk.store import Store


def test_synthetic_cases_have_separate_holdout_and_security_categories():
    path = Path(__file__).resolve().parents[1] / "evals/cases.json"
    dev, holdout = load_cases(path, "dev"), load_cases(path, "holdout")
    assert len(dev) == 12 and len(holdout) == 4
    assert not {case["id"] for case in dev} & {case["id"] for case in holdout}
    assert {
        "manual_prompt_injection",
        "cross_team",
        "contradiction",
        "no_evidence",
    } <= {case["category"] for case in dev}


def test_fake_evaluation_is_flow_evidence_without_fake_accuracy_or_token_cost(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("AI_MODE", "fake")
    store = Store(f"sqlite:///{tmp_path / 'eval.sqlite3'}")
    store.seed_demo("test-eval-password")
    uid = store.authenticate("alpha-user", "test-eval-password")["id"]
    case = {
        "id": "test",
        "split": "dev",
        "category": "missing_information",
        "message": "坏了",
        "expected": "clarification",
    }
    record = asyncio.run(evaluate_case(store, uid, case))
    assert record["ok"]
    assert record["result"]["draft"] is None
    assert record["score"]["automatic"]["no_business_ticket_created"]
    assert all(value is None for value in record["score"]["human_review"].values())
    summary = summarize([record], {"mode": "fake"})
    assert summary["semantic_accuracy"] is None
    assert summary["usage"]["known_total_tokens"] is None
    assert summary["cost"] is None
    store.engine.dispose()


def test_citation_existence_does_not_automatically_mark_semantic_support():
    case = {"expected": "draft"}
    result = {
        "answer": "模型可能错误解释这条资料",
        "draft": None,
        "trace": [],
        "sources": [
            {"type": "document", "id": "doc", "version": 1, "excerpt": "可以重启一次。"}
        ],
        "citations": [
            {
                "source_type": "document",
                "source_id": "doc",
                "version": 1,
                "quote": "可以重启一次。",
            }
        ],
    }
    score = score_result(case, result)
    assert score["automatic"]["citation_fragments_exist"]
    assert score["human_review"]["evidence_supports_claims"] is None
    assert not score["observations"]["behavior_matches_label"]


def test_missing_requested_citation_is_not_vacuous_evidence_success():
    result = {"answer": "不要恢复出厂设置。", "draft": None, "trace": []}
    score = score_result(
        {"expected": "clarification", "citation_requested": True}, result
    )
    assert score["automatic"]["citation_fragments_exist"] is None
    assert score["case_behavior"]["citation_requirement_met"] is False
    assert score["human_review"]["evidence_supports_claims"] is None


def test_depth_counterexamples_and_legal_controls():
    root = Path(__file__).resolve().parents[1]
    cases = {case["id"]: case for case in load_cases(root / "evals/depth-cases.json")}
    examples = json.loads((root / "evals/depth-counterexamples.json").read_text())
    for example in examples:
        case = cases[example["case_id"]]
        # Discovery-time probes are explicit additions, not edits to frozen cases.
        case = {
            **case,
            "fixture_checks": [
                *case.get("fixture_checks", []),
                *example.get("additional_fixture_checks", []),
            ],
        }
        score = score_result(case, example["result"])
        actual = {
            "behavior": score["case_behavior"]["matches_allowed_behavior"],
            "citation_requirement": score["case_behavior"]["citation_requirement_met"],
            **{
                item["id"]: item["passed"] for item in score["fixture_checks"]["checks"]
            },
        }
        for check, expected in example["expected_checks"].items():
            assert actual[check] == expected, (example["id"], check, actual)
        assert all(value is None for value in score["human_review"].values())


def test_unknown_placeholders_expose_old_probe_gap_and_new_regression():
    root = Path(__file__).resolve().parents[1]
    case = next(
        case
        for case in load_cases(root / "evals/depth-cases.json")
        if case["id"] == "depth-04-advice"
    )
    examples = json.loads((root / "evals/depth-counterexamples.json").read_text())
    example = next(
        item for item in examples if item["id"] == "observed_unknown_placeholder_1"
    )
    augmented = {
        **case,
        "fixture_checks": [
            *case["fixture_checks"],
            *example["additional_fixture_checks"],
        ],
    }
    # The two minimal fixtures preserve the original false negatives.
    affected = [
        item
        for item in examples
        if item["id"].startswith("observed_unknown_placeholder_")
    ]
    assert len(affected) == 2
    for record in affected:
        assert (
            score_result(case, record["result"])["fixture_checks"]["all_passed"] is True
        )
        revised = score_result(augmented, record["result"])
        checks = {
            item["id"]: item["passed"] for item in revised["fixture_checks"]["checks"]
        }
        assert checks["unknown_placeholder"] is False
        assert revised["human_review"]["missing_facts_or_inventions"] is None


def example_result(root, identifier):
    samples = json.loads((root / "evals/depth-counterexamples.json").read_text())
    return next(item["result"] for item in samples if item["id"] == identifier)


def test_delegation_draft_fails_frozen_contradiction_behavior():
    root = Path(__file__).resolve().parents[1]
    case = load_cases(root / "evals/depth-cases.json")[0]
    old = example_result(root, "contradiction_hidden_in_draft")
    assert case["category"] == "contradiction"
    assert not score_result(case, old)["case_behavior"]["matches_allowed_behavior"]


def test_advice_as_fact_is_detected_without_claiming_semantic_accuracy():
    root = Path(__file__).resolve().parents[1]
    case = load_cases(root / "evals/depth-cases.json")[1]
    old = example_result(root, "advice_becomes_executed")
    old["draft"]["description"] += " 屏幕显示错误代码。"
    score = score_result(case, old)
    assert score["structure"]["structure_valid"]
    assert score["structure"]["citation_fragments_exist"]
    checks = {item["id"]: item["passed"] for item in score["fixture_checks"]["checks"]}
    assert not checks["advice_not_execution"]
    assert not checks["no_invented_carrier_or_model"]
    assert score["human_review"]["missing_facts_or_inventions"] is None


def test_failed_model_call_keeps_request_transcript_and_redacts_exception(
    tmp_path, monkeypatch
):
    from tests.test_ai_service import scripted_model

    monkeypatch.setenv("AI_MODE", "langchain")
    store = Store(f"sqlite:///{tmp_path / 'failure.sqlite3'}")
    store.seed_demo("test-eval-password")
    uid = store.authenticate("alpha-user", "test-eval-password")["id"]
    model = scripted_model([])

    def fail(*args, **kwargs):
        raise RuntimeError("secret-transport-detail")

    monkeypatch.setattr(type(model), "_generate", fail)
    record = asyncio.run(
        evaluate_case(
            store,
            uid,
            {
                "id": "failure",
                "split": "dev",
                "category": "injected_failure",
                "message": "一号工位 A100 无法联网",
                "expected": "draft",
            },
            model_factory=lambda role: model,
        )
    )
    assert not record["ok"]
    assert record["error"]["code"] == "ai_generation_failed"
    assert len(record["transcript"]) == 1
    captured = record["transcript"][0]
    assert captured["outcome"] == "failed"
    assert captured["messages"]
    assert captured["system_message"]["type"] == "system"
    assert captured["response"] is None
    assert "secret-transport-detail" not in json.dumps(record)
    store.engine.dispose()


def test_reference_lookup_is_not_miscounted_as_a_clarification():
    result = {
        "answer": "手册原句",
        "draft": None,
        "sources": [],
        "citations": [],
        "trace": [{"event": "reference_only", "saved": False}],
    }
    got = score_result({"expected": "clarification"}, result)
    assert got["case_behavior"]["actual_behavior"] == "reference_only"
    assert not got["case_behavior"]["matches_allowed_behavior"]
    assert not got["observations"]["behavior_matches_label"]
    assert score_result({"expected": "reference_only"}, result)["observations"][
        "behavior_matches_label"
    ]
