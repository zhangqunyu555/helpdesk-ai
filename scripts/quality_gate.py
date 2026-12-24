"""Offline behavioral regression checks. No live evaluation or API keys."""

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from retrieval_check import ROOT, report


def require(ok, explanation):
    if not ok:
        raise SystemExit(explanation)


def run_suite(name, minimum_cases, output):
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("OPENAI_", "LANGCHAIN_", "LANGSMITH_"))
    }
    env.update(AI_MODE="fake", PYTHON_DOTENV_DISABLED="1")
    subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts" / "evaluate.py"),
            "--mode",
            "fake",
            "--cases",
            str(ROOT / "evals" / name),
            "--split",
            "all",
            "--output",
            str(output),
        ],
        env=env,
        cwd=ROOT,
        check=True,
    )
    summary = json.loads((output / "summary.json").read_text(encoding="utf-8"))
    require(
        summary["cases"] >= minimum_cases and not summary["failures"],
        f"Incomplete run for {name}",
    )
    for family in (
        "structural_checks",
        "execution_checks",
        "case_behavior_checks",
        "fixture_string_checks",
    ):
        outcome = summary[family]
        if family != "fixture_string_checks" or name == "depth-cases.json":
            require(outcome["total"] >= minimum_cases, f"Missing checks in {family}")
        require(
            outcome["passed"] == outcome["total"], f"{name} failed {family}: {outcome}"
        )
        if outcome["total"]:
            print(f"{family} {outcome['passed']}/{outcome['total']}")
    require(
        summary["semantic_accuracy"] is None,
        "Manual review required before semantic scoring",
    )


def main():
    with tempfile.TemporaryDirectory(prefix="offline-qa-") as temp:
        run_suite("cases.json", 16, Path(temp) / "primary")
        run_suite("depth-cases.json", 4, Path(temp) / "depth")
    retrieval = report()
    for key, result in retrieval["current"]["metrics"].items():
        minimum = 2 if key == "empty_when_absent" else 8
        require(
            result["passed"] == result["total"] >= minimum,
            f"Retrieval regression {key}: {result}",
        )
        print(key, retrieval["baseline"]["metrics"][key], "->", result)
    print(
        "PASS synthetic development cases. No inference. Semantic accuracy unmeasured."
    )


if __name__ == "__main__":
    main()
