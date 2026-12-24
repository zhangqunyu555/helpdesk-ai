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
    }
    b = {**a, "revision": "new"}
    validate_pairs({"combined-before": a, "combined-after": b})
    for key, value in (
        ("seconds", 60),
        ("model", "different"),
        ("seed_manuals", 200),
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


@pytest.mark.parametrize("label", ["soak-40", "gateway-peak"])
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
