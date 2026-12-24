import json

import pytest

from scripts import source_check


def test_distinct_application_and_benchmark_commits_and_overlapping_paths(
    tmp_path, monkeypatch
):
    before, runner = "a" * 40, "b" * 40
    one, two, three = "1" * 64, "2" * 64, "3" * 64
    store = {
        (before, "helpdesk/store.py"): one,
        (runner, "scripts/field_eval.py"): two,
        (runner, "scripts/benchmarks/visits.py"): three,
        (runner, "scripts/visits.py"): one,
    }
    monkeypatch.setattr(source_check, "digest", lambda c, path: store.get((c, path)))
    spec = {
        "revision": before,
        "app": {"store.py": one},
        "harness": {"field_eval.py": two, "visits.py": three},
    }
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({"spec": spec}))
    assert source_check.check_run(tmp_path, runner) == (1, 2)
    with pytest.raises(ValueError, match="field_eval.py"):
        source_check.check_run(tmp_path, before)
    spec["app"]["store.py"] = two
    manifest.write_text(json.dumps({"spec": spec}))
    with pytest.raises(ValueError, match="helpdesk/store.py"):
        source_check.check_run(tmp_path, runner)


def test_compose_gateway_and_recorded_probes_are_checked_together(
    tmp_path, monkeypatch
):
    revision = "a" * 40
    expected = "6" * 64
    store = {
        "main.py",
        "compose.ha.yaml",
        "scripts/visits.py",
        "scripts/benchmarks/load.py",
    }

    def blob(sha, path):
        return expected if sha == revision and path in store else None

    monkeypatch.setattr(source_check, "digest", blob)
    info = {
        "revision": revision,
        "application_files": {"main.py": expected},
        "ingress_files": {"compose.ha.yaml": expected},
        "harness": {"scripts/visits.py": expected, "benchmarks/load.py": expected},
    }
    summary = tmp_path / "summary.json"
    summary.write_text(json.dumps({"manifest": info}))
    assert source_check.check_run(tmp_path) == (1, 3)
    info["ingress_files"]["compose.ha.yaml"] = None
    summary.write_text(json.dumps({"manifest": info}))
    with pytest.raises(ValueError, match="digest"):
        source_check.check_run(tmp_path)
    info["ingress_files"]["compose.ha.yaml"] = expected
    summary.write_text(json.dumps({"manifest": info}))
    store.remove("compose.ha.yaml")
    with pytest.raises(ValueError, match="compose.ha.yaml"):
        source_check.check_run(tmp_path)
    summary.write_text(json.dumps({"revision": revision}))
    with pytest.raises(ValueError, match="No source digests"):
        source_check.check_run(tmp_path)


@pytest.mark.parametrize(
    "rev,path",
    [("HEAD", "main.py"), ("a" * 40, "../outside"), ("a" * 40, "main.py:secret")],
)
def test_only_commit_ids_and_normal_relative_file_keys(rev, path):
    with pytest.raises(ValueError):
        source_check.digest(rev, path)
