import io
from zipfile import ZipFile

import pytest

from scripts.recheck_evidence import extract, verify_run


def test_replay_only_extracts_single_layer_json_data(tmp_path):
    source = io.BytesIO()
    with ZipFile(source, "w") as z:
        z.writestr("memory-before/rows.json", "[]")
    assert extract(source, tmp_path) == {"memory-before"}
    assert (tmp_path / "memory-before" / "rows.json").read_text() == "[]"
    for filename in (
        "../escaped.json",
        "other/main.py",
        "/absolute.json",
        "group/x/inline.json",
        "a/../note.json",
    ):
        source = io.BytesIO()
        with ZipFile(source, "w") as z:
            z.writestr(filename, "malformed")
        with pytest.raises(ValueError):
            extract(source, tmp_path)


def test_positive_counts_do_not_hide_missing_episodes_or_outage_windows(tmp_path):
    trial = tmp_path / "memory-after"
    trial.mkdir()
    (trial / "summary.json").write_text(
        '{"database":{"tickets":0,"drafts":120},"results":{"all_facts":30},"cases":30}'
    )
    (trial / "rows.json").write_text("[]")
    with pytest.raises(ValueError):
        verify_run(trial)
    trial = tmp_path / "recovery-pre"
    trial.mkdir()
    (trial / "summary.json").write_text('{"results":{}}')
    with pytest.raises(ValueError):
        verify_run(trial)


def test_pair_configuration_may_only_differ_by_revision_and_run_metadata():
    from scripts.recheck_evidence import validate_pairs

    a = {
        "revision": "before",
        "window_seconds": 30,
        "rates": [30],
        "harness_sha256": "abc",
    }
    b = {**a, "revision": "after", "application_files_sha256": "b", "started": "later"}
    content = {"pair-before": {"manifest": a}, "pair-after": {"manifest": b}}
    validate_pairs(content)
    for key, value in (("extra", 1), ("rates", [5]), ("harness_sha256", "xyz")):
        with pytest.raises(ValueError):
            validate_pairs({**content, "pair-after": {"manifest": {**b, key: value}}})


def test_rejects_missing_or_wrong_semantic_rows(tmp_path):
    import json

    run = tmp_path / "semantic-dev-large"
    run.mkdir()
    (run / "summary.json").write_text(json.dumps({"measurements": {}, "split": "dev"}))
    (run / "rows.json").write_text("[]")
    with pytest.raises(ValueError):
        verify_run(run)


def test_combined_pair_must_compare_the_same_workload():
    from scripts.recheck_evidence import validate_pairs

    a = {
        "revision": "old",
        "synthetic": True,
        "processes": 2,
        "mode": "local-model",
        "seconds": 300,
        "rate": 10,
        "provider_limit": 2,
        "model": "test",
        "harness": "fixed",
        "seed_tickets": 1000000,
        "seed_manuals": 10000,
        "observer_timeout_s": 180,
    }
    b = {**a, "revision": "new"}
    validate_pairs({"combined-before": a, "combined-after": b})
    fixed = {**b, "revision": "fixed"}
    valid = {"combined-before": a, "combined-after": b, "combined-fixed": fixed}
    validate_pairs(valid)
    final = {**b, "revision": "final"}
    validate_pairs({**valid, "combined-final": final})
    for bad in (a, fixed, {**final, "rate": 20}, {**final, "harness": "changed"}):
        with pytest.raises(ValueError):
            validate_pairs({**valid, "combined-final": bad})
    with pytest.raises(ValueError):
        validate_pairs(
            {"combined-before": a, "combined-after": b, "combined-final": final}
        )
    with pytest.raises(ValueError):
        validate_pairs({"combined-fixed": fixed})
    with pytest.raises(ValueError):
        validate_pairs({"combined-before": a, "combined-after": b, "combined-fixed": b})
    with pytest.raises(ValueError):
        validate_pairs(
            {
                "combined-before": a,
                "combined-after": b,
                "combined-fixed": {**fixed, "harness": "different"},
            }
        )

    for key, value in (
        ("seconds", 60),
        ("model", "different"),
        ("seed_manuals", 200),
        ("observer_timeout_s", 60),
        ("harness", "different"),
    ):
        with pytest.raises(ValueError):
            validate_pairs({"combined-before": a, "combined-after": {**b, key: value}})


def test_pilot_windows_are_read_from_results_not_fabricated_from_folder_name():
    from scripts.load_report import pilot_layout

    trial = {f"mixed-10-{i}": {"window_s": 20} for i in (1, 2)}
    trial.update({f"burst-{i}": {"window_s": 0} for i in (1, 2)})
    assert pilot_layout(trial) == {"repeat": 2, "window_seconds": 20, "pilot": True}
    with pytest.raises(ValueError):
        pilot_layout({**trial, "mixed-10-2": {"window_s": 30}})
    with pytest.raises(ValueError):
        pilot_layout({**trial, "burst-4": {"window_s": 0}})


@pytest.mark.parametrize(
    "label",
    ["pair-standard", "soak-40", "gateway-peak", "gateway-stress", "manual-replay"],
)
def test_sustained_and_peak_comparisons_require_the_same_window_and_sampler(label):
    from scripts.recheck_evidence import validate_pairs

    manifest = {"sample_resources": True, "window_seconds": 60, "revision": "A"}
    left = {label + "-before": {"manifest": manifest}}
    with pytest.raises(ValueError):
        validate_pairs(left)
    for field, altered in (("window_seconds", 30), ("sample_resources", False)):
        with pytest.raises(ValueError, match=field):
            validate_pairs(
                {
                    **left,
                    label + "-after": {"manifest": {**manifest, field: altered}},
                }
            )
    validate_pairs(
        {
            **left,
            label + "-after": {"manifest": {**manifest, "revision": "B"}},
        }
    )


def test_retrieval_comparison_rejects_planner_or_model_changes():
    from scripts.recheck_evidence import check_revision_pair

    base = {
        "app": {"guarded.py": "old", "embeddings.py": "A"},
        "strategy": "guarded",
        "encoder": "local-bge",
        "mode": "local-model",
        "split": "transfer",
    }
    candidate = {**base, "app": {"guarded.py": "old", "embeddings.py": "B"}}
    check_revision_pair("field-transfer", base, candidate)
    for key, value in (
        ("app", {"guarded.py": "new", "embeddings.py": "B"}),
        ("strategy", "single"),
        ("encoder", "different"),
        ("split", "dev"),
        ("mode", "fake"),
    ):
        with pytest.raises(ValueError):
            check_revision_pair("field-transfer", base, {**candidate, key: value})
    left = {**base, "split": "challenge"}
    right = {
        **candidate,
        "split": "challenge",
        "app": {"guarded.py": "new", "embeddings.py": "A"},
    }
    check_revision_pair("field-rerun-challenge", left, right)
    with pytest.raises(ValueError):
        check_revision_pair("field-rerun-holdout", left, right)
    with pytest.raises(ValueError):
        check_revision_pair(
            "field-rerun-transfer",
            base,
            {**candidate, "app": {"guarded.py": "new", "embeddings.py": "B"}},
        )


def test_recompute_role_check_from_confirmed_input_and_saved_header():
    from scripts.recheck_evidence import check_role_replay

    cases = {"abc": {"device": "X33", "site": "南门", "message": "南门/X33 断网"}}
    result = {
        "id": "abc",
        "confirmation": "设备编号是 X33。",
        "first": {"saved": False},
        "plain": {"saved": False},
        "resumed": {
            "saved": True,
            "roles_match": False,
            "fields": {"site": "南门/X33", "device": "X33"},
        },
    }
    record = {"results": [result], "drafts": 1, "tickets": 0, "model_calls": 3}
    check_role_replay(record, cases)
    for change in (
        {"confirmation": "设备编号是 X34。"},
        {"resumed": {**result["resumed"], "roles_match": True}},
        {"resumed": {**result["resumed"], "fields": {"device": "X33", "site": "北门"}}},
        {"plain": {"saved": True}},
    ):
        with pytest.raises(ValueError):
            check_role_replay({**record, "results": [{**result, **change}]}, cases)
    for change in (
        {"drafts": 0},
        {"tickets": 1},
        {"results": []},
        {"results": [result, result]},
    ):
        with pytest.raises(ValueError):
            check_role_replay({**record, **change}, cases)


def test_pair_each_delayed_generation_with_its_original_user_and_wave():
    from scripts.benchmarks.load import stats
    from scripts.recheck_evidence import check_cluster

    good = {"status": 200, "ms": 1200, "ok": True}
    success = dict(
        good,
        stage="burst",
        wave=1,
        index=0,
        server=0,
        tokens=100,
        reason=None,
        retry_after=None,
    )
    rejected = dict(
        success,
        index=1,
        server=1,
        status=429,
        ok=False,
        tokens=None,
        reason="AI_CLUSTER_BUSY",
        retry_after="1",
    )
    retried = dict(success, index=1, server=1, stage="paced")
    data = {"generations": [success, rejected, retried], "searches": [good, good]}
    summary = {
        "mode": "local-model",
        "rounds": 1,
        "offered_per_round": 2,
        "processes": 2,
        "provider_limit": 1,
        "peak_accepted_at_provider": 1,
        "provider": {"accepted": 2, "limited": 0, "offered": 2, "failed": 0},
        "burst": stats([success, rejected]),
        "paced": stats([retried]),
        "read_only_search": stats(data["searches"]),
        "measured_tokens": 200,
        "rows_with_usage": 2,
        "rejections": {"AI_CLUSTER_BUSY": 1},
        "sql": {
            "confirmed": 3,
            "distinct_sources": 3,
            "drafts": 3,
            "receipts": 3,
            "ticket_events": 3,
            "tickets": 3,
        },
    }
    check_cluster(data, summary)
    for i, changes in [
        (2, {"index": 0, "server": 0}),
        (2, {"wave": 2}),
        (1, {"retry_after": None}),
        (0, {"tokens": 0}),
    ]:
        rows = data["generations"].copy()
        rows[i] = dict(rows[i], **changes)
        with pytest.raises(ValueError):
            check_cluster(dict(data, generations=rows), summary)
    with pytest.raises(ValueError):
        check_cluster(
            data, dict(summary, provider=dict(summary["provider"], offered=3))
        )


def test_precise_incident_location_is_scored_separately_from_content():
    from scripts.recheck_evidence import header_matches

    rows = [
        {
            "device": "N112",
            "actions": [
                {
                    "action": "resume",
                    "draft": {
                        "description": "设备 N112 · 地点 在东侧会议室\n接上网线后也无法联网"
                    },
                },
                {
                    "action": "profile",
                    "draft": {
                        "description": "设备 N112 · 地点 B100\n接上网线后也无法联网"
                    },
                },
                {"action": "retype", "draft": None},
            ],
        }
    ]
    assert header_matches(rows) == {"resume": 0, "profile": 1, "retype": 0}
    rows[0]["actions"][0]["draft"]["description"] = "设备 N112 · 地点 东侧会议室\n前文"
    assert header_matches(rows)["resume"] == 1


def test_followup_comparison_keeps_the_full_intermediate_run_and_measurement_code():
    from scripts.recheck_evidence import validate_pairs

    base = {
        "mode": "local-model",
        "model": "same",
        "cases": 30,
        "harness": {"core": "A"},
        "processes": 2,
    }
    valid = {
        name: dict(base, revision=version)
        for name, version in zip(
            ["continuation", "continuation-tuned", "continuation-final"],
            ["1", "2", "3"],
            strict=True,
        )
    }
    validate_pairs(valid)
    for key, value in (
        ("model", "changed"),
        ("cases", 20),
        ("harness", {"core": "B"}),
        ("revision", "2"),
    ):
        with pytest.raises(ValueError):
            validate_pairs(
                {
                    **valid,
                    "continuation-final": {**valid["continuation-final"], key: value},
                }
            )
    del valid["continuation-tuned"]
    with pytest.raises(ValueError):
        validate_pairs(valid)


def test_mixed_dispatch_checks_fields_not_original_text_or_ticket_intent():
    from scripts.combined import incident
    from scripts.recheck_evidence import mixed_dispatch

    task = incident(6)
    ok = {
        "case": task,
        "ok": True,
        "saved": True,
        "i": 6,
        "text": "A202 · 频繁断网\n设备 A202 · 地点 分拣台\n\n报修人原文\n"
        + task["message"],
    }
    wrong = {
        **ok,
        "i": 7,
        "text": "分拣台的 A202 · 频繁断网\n设备 分拣台的 A202 · 地点 A202\n\n报修人原文\n"
        + task["message"],
    }
    missing = {"i": 8, "case": task, "ok": False, "saved": False}
    unsupported = {**ok, "i": 9, "ok": False}
    assert mixed_dispatch([ok, wrong, missing, unsupported]) == {
        "precise_headers": 2,
        "passed_with_precise_header": 1,
        "saved_mismatch_indices": [7],
    }


def test_location_review_rejects_label_drift_and_unearned_success():
    import json
    from pathlib import Path

    from scripts.recheck_evidence import check_locations

    path = (
        Path(__file__).resolve().parents[1]
        / "docs"
        / "evidence"
        / "field-locations-before.json"
    )
    record = json.loads(path.read_text())
    check_locations(record)
    source = record["results"][0]
    for changed in ({"ok": not source["ok"]}, {"id": "different"}, {"calls": 999}):
        with pytest.raises(ValueError):
            check_locations(
                {**record, "results": [{**source, **changed}, *record["results"][1:]]}
            )
    with pytest.raises(ValueError):
        check_locations({**record, "cases": record["cases"][1:]})


@pytest.mark.parametrize(
    "group",
    ["field-release-challenge", "field-symptom-challenge", "field-label-challenge"],
)
def test_final_location_run_must_match_inputs_and_change_only_planner(group):
    from scripts.recheck_evidence import check_revision_pair

    sample = {
        "app": {"guarded.py": "a", "store.py": "a"},
        "encoder": "B",
        "strategy": "guarded",
        "mode": "local-model",
        "split": "challenge",
    }
    new = {**sample, "app": {**sample["app"], "guarded.py": "b"}}
    check_revision_pair(group, sample, new)
    for item in (
        sample,
        {**new, "encoder": "none"},
        {**new, "app": {"guarded.py": "b", "store.py": "b"}},
    ):
        with pytest.raises(ValueError):
            check_revision_pair(group, sample, item)


def test_browser_recheck_requires_the_same_dispatch_after_resolution():
    import json
    from pathlib import Path

    from scripts.recheck_evidence import check_browser

    data = json.loads(
        (
            Path(__file__).resolve().parents[1] / "docs/evidence/browser-hybrid.json"
        ).read_bytes()
    )
    result = data["result"]
    check_browser("browser-hybrid", result)
    with pytest.raises(ValueError):
        check_browser("browser-confirmed", result)
    detail = {"header": "设备 A100 · 地点 二楼会议室", "events": 3, "unchanged": True}
    check_browser("browser-confirmed", {**result, "dispatch": detail})
    for bad in (
        {"header": "设备 二楼会议室 · 地点 A100"},
        {"events": 2},
        {"unchanged": False},
    ):
        with pytest.raises(ValueError):
            check_browser(
                "browser-confirmed", {**result, "dispatch": {**detail, **bad}}
            )
    for bad in (
        {"confirms": 2},
        {"frontendErrors": ["UnhandledError"]},
        {"reference": {**result["reference"], "saved": True}},
        {"reference": {**result["reference"], "tokens": 0}},
        {"steps": [{**result["steps"][0], "saved": True}, result["steps"][1]]},
    ):
        with pytest.raises(ValueError):
            check_browser("browser-hybrid", {**result, **bad})


def test_new_case_acceptance_does_not_allow_swapping_the_model_data_or_candidate():
    from scripts.benchmarks import fresh
    from scripts.recheck_evidence import check_fresh

    base = {
        "split": "fresh",
        "mode": "local-model",
        "cohort_sha256": fresh.COHORT,
        "model_tag": fresh.MODEL,
        "strategy": "single",
        "encoder": None,
        "app_sha256": fresh.BASELINE,
    }
    candidate = {
        **base,
        "strategy": "guarded",
        "encoder": fresh.ENCODER,
        "app_sha256": fresh.CANDIDATE,
    }
    check_fresh(base, candidate)
    for patch in (
        {"mode": "fake"},
        {"model_tag": "another"},
        {"cohort_sha256": "another"},
        {"split": "dev"},
        {"strategy": "single"},
        {"encoder": None},
        {"app_sha256": fresh.BASELINE},
    ):
        with pytest.raises(ValueError):
            check_fresh(base, {**candidate, **patch})
    for patch in (
        {"mode": "fake"},
        {"model_tag": "another"},
        {"cohort_sha256": "another"},
        {"split": "dev"},
        {"strategy": "guarded"},
        {"encoder": fresh.ENCODER},
        {"app_sha256": fresh.CANDIDATE},
    ):
        with pytest.raises(ValueError):
            check_fresh({**base, **patch}, candidate)


def test_visit_overlap_uses_a_shared_clock_and_separates_reading_delays():
    from scripts.recheck_evidence import visit_overlap

    def visit(*pairs):
        return {
            "rows": [
                {"at": start, "ms": length, "inflight": 1} for start, length in pairs
            ]
        }

    observed = [visit((0, 1000), (4, 1000)), visit((1, 1000)), visit((1.5, 1000))]
    assert visit_overlap(observed) == {"requests": 2, "sessions": 3}
    assert visit_overlap(observed[:2]) == {"requests": 1, "sessions": 2}
    for bad in (visit(), visit((0, -1)), visit((0, 1100), (1, 1000))):
        with pytest.raises(ValueError):
            visit_overlap([bad])


def test_pool_comparison_keeps_same_server_and_arrival_plan():
    from scripts.recheck_evidence import validate_pairs

    settings = {
        "application_files_sha256": "abc",
        "revision": "ab1",
        "rates": [600],
        "replicas": 2,
        "gateway": True,
        "client_pool": "shared",
    }
    left = {"gateway-client-shared": {"manifest": settings}}

    def both(**changes):
        return {
            **left,
            "gateway-client-slots": {
                "manifest": {**settings, "client_pool": "slots", **changes}
            },
        }

    validate_pairs(both())
    for bad in (
        left,
        both(client_pool="shared"),
        both(revision="ab2"),
        both(application_files_sha256="z"),
        both(rates=[400]),
    ):
        with pytest.raises(ValueError):
            validate_pairs(bad)


def test_browser_review_checks_the_printed_warning_and_editable_label():
    import json
    from pathlib import Path

    from scripts.recheck_evidence import check_browser

    result = json.loads(
        (
            Path(__file__).resolve().parents[1] / "docs/evidence/browser-confirmed.json"
        ).read_bytes()
    )["result"]
    with pytest.raises(ValueError):
        check_browser("browser-final", result)
    a, b = result["steps"]
    latest = {
        "warning": "以下为相近手册的候选原文，请先核对设备型号和故障现象。",
        "clarify": {**a, "issue": "请说明实际观察到的故障现象。"},
        "label": {
            **b,
            "header": "设备 R801 盘点手持机 · 地点 库区 B206",
            "title": "R801 盘点手持机 · 同步后清单变空",
            "original_in_editor": True,
        },
    }
    check_browser("browser-final", {**result, "spot": latest})
    for bad in (
        {"warning": "请核对"},
        {"clarify": {**latest["clarify"], "saved": True}},
        {"clarify": {**latest["clarify"], "issue": "请补充设备所在的地点或区域。"}},
        {"label": {**latest["label"], "title": "盘点手持机"}},
        {"label": {**latest["label"], "header": "设备 盘点手持机 · 地点 R801"}},
        {"label": {**latest["label"], "original_in_editor": False}},
        {"label": {**latest["label"], "api_ms": 0}},
    ):
        with pytest.raises(ValueError):
            check_browser("browser-final", {**result, "spot": {**latest, **bad}})
