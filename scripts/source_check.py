"""Match the file digests in extracted runs to a full, local Git checkout."""

import argparse
import hashlib
import json
import os
import re
import subprocess
from functools import lru_cache
from pathlib import Path


@lru_cache(maxsize=2048)
def digest(revision, name):
    if not re.fullmatch(r"[0-9a-f]{7,40}", revision) or not re.fullmatch(
        r"(?:[a-zA-Z0-9_-]+/)*[a-zA-Z0-9_-]+(?:\.[a-zA-Z0-9_-]+)*", name
    ):
        raise ValueError("Expected an ordinary Git file and commit ID")
    result = subprocess.run(
        ["git", "cat-file", "blob", f"{revision}:{name}"],
        cwd=Path(__file__).resolve().parents[1],
        env={**os.environ, "GIT_NO_LAZY_FETCH": "1"},
        capture_output=True,
        check=False,
    )
    return hashlib.sha256(result.stdout).hexdigest() if result.returncode == 0 else None


def check_run(folder, driver=None):
    manifest = folder / "manifest.json"
    record = json.loads(
        (manifest if manifest.is_file() else folder / "summary.json").read_bytes()
    )
    spec = record.get("manifest", record.get("spec", record))
    application = list(spec.get("application_files", {}).items())
    application.extend(("helpdesk/" + p, d) for p, d in spec.get("app", {}).items())
    harness = list(spec.get("harness", {}).items()) + list(
        spec.get("ingress_files", {}).items()
    )
    if not application and not harness:
        raise ValueError("No source digests were recorded for this run")
    if not all(
        isinstance(value, str) and re.fullmatch(r"[a-f0-9]{64}", value)
        for _, value in application + harness
    ):
        raise ValueError("Missing or malformed source digest")
    revision = spec["revision"]
    for path, expected in application:
        if digest(revision, path) != expected:
            raise ValueError(
                f"Application mismatch or missing Git object: {revision}:{path}"
            )
    for path, expected in harness:
        # Some early drivers stored the basename. Require a matching file at
        # the chosen revision and never fall back to a file at another commit.
        choices = (path,)
        if not path.startswith(("scripts/", "deploy/", "compose.")):
            choices = ("scripts/" + path, "scripts/benchmarks/" + path)
        if not any(
            digest(driver or revision, candidate) == expected for candidate in choices
        ):
            raise ValueError(
                f"Driver mismatch or missing Git object: {driver or revision}:{path}"
            )
    return len(application), len(harness)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("run", type=Path, nargs="+", help="Extracted run directories")
    cli.add_argument(
        "--driver", help="Testing code commit, defaults to each app commit"
    )
    args = cli.parse_args()
    for folder in args.run:
        try:
            app, scripts = check_run(folder, args.driver)
        except (OSError, KeyError, ValueError) as error:
            cli.error(f"{folder.name}: {error}")
        print(f"{folder.name}: {app} application and {scripts} driver digests matched")


if __name__ == "__main__":
    main()
