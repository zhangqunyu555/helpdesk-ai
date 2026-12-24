"""Verify repeat accounting and reproducible inputs, without paid provider calls."""

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
from uuid import uuid4

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("compare", [False, True])
def test_evaluation_keeps_replay_templates_and_counts_trials(tmp_path, compare):
    secret = f"test-only-{uuid4().hex}"
    cases = tmp_path / "cases.json"
    cases.write_text(
        json.dumps(
            [
                {
                    "id": "replay-template",
                    "split": "dev",
                    "category": "authorization",
                    "message": "请查看 {{beta_ticket_id}} 的工单",
                    "expected": "clarification",
                }
            ],
            ensure_ascii=False,
        )
    )
    output = tmp_path / "run"
    command = [
        sys.executable,
        str(ROOT / "scripts/evaluate.py"),
        "--mode",
        "fake",
        "--cases",
        str(cases),
        "--repeats",
        "2",
        "--output",
        str(output),
    ]
    if compare:
        command.append("--compare")
    strategies = ["fixed", "single", "multi"] if compare else ["single"]
    attempts = 2 * len(strategies)
    completed = subprocess.run(
        command,
        check=False,
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=60,
        env={**os.environ, "OPENAI_API_KEY": secret},
    )
    assert completed.returncode == 0, completed.stderr
    records = [
        json.loads(line) for line in (output / "results.jsonl").read_text().splitlines()
    ]
    assert len(records) == attempts
    assert [record["trial"] for record in records] == [1, 2] * len(strategies)
    assert len({record["case_id"] for record in records}) == 1
    assert "{{beta_ticket_id}}" in (output / "cases.json").read_text()
    assert "{{beta_ticket_id}}" not in (output / "resolved-cases.json").read_text()
    manifest = json.loads((output / "manifest.json").read_text())
    assert manifest["config"]["planned_attempts"] == attempts
    assert manifest["config"]["independent_cases"] == 1
    summary = json.loads((output / "summary.json").read_text())
    assert summary["attempts"] == attempts
    assert summary["cases"] == summary["independent_cases"] == 1
    for strategy in strategies:
        assert summary["by_strategy"][strategy]["config"]["planned_attempts"] == 2
        assert summary["by_strategy"][strategy]["attempts"] == 2
    for relative, expected in manifest["sha256"].items():
        path = (
            output / relative
            if relative in ("cases.json", "corpus.json")
            else output / "snapshot" / relative
        )
        assert hashlib.sha256(path.read_bytes()).hexdigest() == expected
    for path in output.rglob("*"):
        if path.is_file():
            assert secret not in path.read_text()
    # Reusing a directory must preserve the original evidence.
    original = (output / "results.jsonl").read_bytes()
    repeated = subprocess.run(
        command, cwd=ROOT, capture_output=True, text=True, timeout=60, check=False
    )
    assert repeated.returncode != 0
    assert (output / "results.jsonl").read_bytes() == original
