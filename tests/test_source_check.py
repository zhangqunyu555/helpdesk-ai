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


def test_full_catalog_cannot_drop_relabel_or_double_count_runs(tmp_path, monkeypatch):
    sha, hash_ = "0" * 40, "e" * 64
    for name in ("sample", "old"):
        directory = tmp_path / name
        directory.mkdir()
        spec = {"name": name}
        if name == "sample":
            spec.update(revision=sha, application_files={"main.py": hash_})
        (directory / "summary.json").write_text(json.dumps(spec))

    def file(revision, path):
        return hash_ if (revision, path) == (sha, "main.py") else None

    monkeypatch.setattr(source_check, "digest", file)
    counts = {"driver": sha, "application_files": 1, "driver_files": 0}
    catalog = {"matched": {"sample": counts}, "unmatched": [], "no_digests": ["old"]}
    names = {"sample", "old"}
    assert source_check.check_catalog(tmp_path, names, catalog) == (1, 0)
    for patch in (
        {"no_digests": []},
        {"no_digests": ["old", "sample"]},
        {"no_digests": ["old", "old"]},
        {"matched": {}, "no_digests": ["old", "sample"]},
        {"matched": {}, "unmatched": ["sample"]},
        {"matched": {"sample": {**counts, "driver_files": 1}}},
        {"matched": {"sample": {**counts, "driver": "HEAD"}}},
    ):
        with pytest.raises(ValueError):
            source_check.check_catalog(tmp_path, names, {**catalog, **patch})
    monkeypatch.setattr(source_check, "digest", lambda *_: None)
    with pytest.raises(ValueError, match="main.py"):
        source_check.check_catalog(tmp_path, names, catalog)


def test_only_the_known_driver_gap_may_remain_unmatched(tmp_path, monkeypatch):
    sample = tmp_path / "before-std2"
    sample.mkdir()
    catalog = {"matched": {}, "unmatched": [sample.name], "no_digests": []}
    expected = "e" * 64
    (sample / "manifest.json").write_text(
        json.dumps(
            {
                "revision": "a" * 40,
                "application_files": {"main.py": expected},
                "harness": {"scripts/benchmarks/fixtures.py": expected},
            }
        )
    )
    files = {"main.py": expected}
    monkeypatch.setattr(source_check, "digest", lambda _, path: files.get(path))
    assert source_check.check_catalog(tmp_path, {sample.name}, catalog) == (0, 0)
    files["scripts/benchmarks/fixtures.py"] = expected
    with pytest.raises(ValueError, match="pilot"):
        source_check.check_catalog(tmp_path, {sample.name}, catalog)
    del files["main.py"]
    with pytest.raises(ValueError, match="main.py"):
        source_check.check_catalog(tmp_path, {sample.name}, catalog)
