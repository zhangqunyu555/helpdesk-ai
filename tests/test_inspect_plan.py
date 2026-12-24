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


def test_followup_header_is_checked_as_literal_evidence_and_never_logs_free_text():
    from scripts.inspect_resume import observe

    case = examples()["v05-notes"]
    item = {
        "title": "F899 · 权限不足",
        "description": "设备 F899 · 地点 南门/F899\n\n报修人原文\n" + case["message"],
    }
    result = {
        "answer": "请核对",
        "draft": item,
        "blocking_issues": [],
        "citations": [],
        "trace": [],
    }
    assert observe(case, result)["fields"] == {"device": "F899", "site": "南门/F899"}
    item["description"] = (
        "设备 F899 · 地点 unrelated-model-data\n\n报修人原文\n" + case["message"]
    )
    record = observe(case, result)
    assert record["fields"]["site"] == "[nonliteral]"
    assert "unrelated-model-data" not in json.dumps(record)
    item["description"] = "unrelated-model-data"
    assert observe(case, result)["fields"] is None


def test_profile_diagnostic_keeps_the_same_message_and_changes_only_the_boundary():
    from helpdesk.guarded import planning_input
    from scripts.inspect_plan import profile_examples

    joined = profile_examples("joined")
    separated = profile_examples("separate")
    assert len(joined) == len(separated) == 6
    assert joined.keys() == separated.keys()
    for key, case in separated.items():
        assert case["message"] == joined[key]["message"]
        assert case["latest"] == case["message"].split("\n")[1]
        old_rules, old = planning_input(case["message"], None, joined[key]["latest"])
        new_rules, new = planning_input(case["message"], None, case["latest"])
        assert old == {"message": case["message"]}
        assert old_rules != new_rules and new == {**old, "latest": case["latest"]}
    assert "按一次字母会输入两遍" in separated["B492-B114"]["latest"]


def test_diagnostic_measures_punctuation_difference_without_echoing_other_text():
    from scripts.inspect_plan import profile_examples

    cases = profile_examples("punctuation")
    assert list(cases) == ["P037-B101", "H617-B110", "L240-B111", "B492-B114"]
    for name, case in cases.items():
        device, site = name.split("-")
        message = case["message"]
        latest = case["latest"]
        symptom = latest.split("。")[0]
        fields = Plan(
            action="report",
            device=device,
            site=site,
            symptom=symptom + ".",
            conflict=False,
            missing=[],
        )
        result = explain(message, fields, latest=latest)
        assert result["matches_except_final_stop"]
        assert result["extracted"]["symptom"] == "[nonliteral]"
        assert result["blocked"] == ["symptom"]
        assert "matches_except_final_stop" not in explain(message, fields)
        for replacement in (
            symptom,
            symptom + "。",
            "non-source-text.",
            symptom[1:] + ".",
        ):
            fields.symptom = replacement
            result = explain(message, fields, latest=latest)
            assert not result["matches_except_final_stop"]
            assert "non-source-text" not in json.dumps(result)


def test_location_probes_hold_the_incident_constant_and_require_exact_roles():
    from scripts.inspect_resume import location_cases, location_pass

    cases = location_cases()
    assert len(cases) == 30 and len({case["id"] for case in cases}) == 30
    for i in range(0, len(cases), 3):
        owner, place, explicit = cases[i : i + 3]
        assert owner["device"] == place["device"] == explicit["device"]
        assert (
            owner["message"].partition("。")[0]
            == explicit["message"].partition("。")[0]
        )
        assert not owner["site"] and place["site"] == explicit["site"]
        for case in (owner, place, explicit):
            assert case["device"] in case["message"] and case["site"] in case["message"]
            asked = {"saved": False, "fields": None, "asked": True, "symptom": False}
            assert location_pass(case, asked) == (case is owner)
            assert not location_pass(case, {**asked, "asked": False})
            bad = {
                "saved": True,
                "fields": {"site": case["device"], "device": case["device"]},
                "asked": False,
                "symptom": True,
            }
            assert not location_pass(case, bad)
            if case["site"]:
                good = bad | {
                    "fields": {"site": case["site"], "device": case["device"]}
                }
                assert location_pass(case, good)
                assert not location_pass(case, {**good, "symptom": False})
