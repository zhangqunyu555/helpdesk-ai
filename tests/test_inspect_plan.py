import json

from helpdesk.guarded import Plan
from scripts.inspect_plan import examples, explain


def test_diagnostic_separates_inference_from_the_rule_and_does_not_echo_guesses():
    observation = "会议室 X33 报 E222，反复断网。请报修。"
    fields = Plan(
        action="report",
        device="E222",
        site="会议室 X33",
        symptom="反复断网",
        conflict=False,
        missing=[],
    )
    detail = explain(observation, fields)
    assert detail["extracted"]["device"] == "E222"
    assert detail["aligned"]["device"] == "X33"
    assert detail["aligned"]["site"] == "会议室"
    assert not detail["blocked"]
    fields.device = "guessed-name"
    fields.missing = ["device"]
    detail = explain(observation, fields)
    assert "guessed-name" not in json.dumps(detail)
    assert detail["blocked"] == ["device"]
    assert detail["missing"] == ["device"]


def test_diagnostic_accepts_only_fixed_synthetic_equipment_cases():
    inputs = examples()
    assert len(inputs) == 8 and len(set(inputs)) == 8
    assert "v05-notes" in inputs and "v01-mixed" in inputs
    assert all(
        q in ("draft", "clarify") for q in (c["expected"] for c in inputs.values())
    )


def test_followup_measures_header_roles_separately_from_the_incident_text():
    from scripts.inspect_resume import observe

    case = examples()["v01-notes"]
    draft = {
        "title": "N112 · 网络不通",
        "description": "设备 N112 · 地点 东侧会议室｜N112\n" + case["message"],
    }
    response = {
        "answer": "请核对",
        "draft": draft,
        "blocking_issues": [],
        "citations": [],
        "trace": [],
    }
    mixed = observe(case, response)
    assert mixed["contains_facts"] and not mixed["roles_match"]
    draft["description"] = "设备 N112 · 地点 东侧会议室\n" + case["message"]
    assert observe(case, response)["roles_match"]
    response["draft"] = None
    assert not observe(case, response)["roles_match"]
