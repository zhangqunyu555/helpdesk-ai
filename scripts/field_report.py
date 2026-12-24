"""Verify the raw cohort against the labels before comparing two measured runs."""

import argparse
import hashlib
import json
import math
import random
import re
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.benchmarks import scenarios
from scripts.benchmarks.field_score import aggregate, assess, summary
from scripts.benchmarks.loopback import totals


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def review_ids(cases):
    """Select one per family without using either version's actions or outputs."""
    return {
        family: min(
            [c["id"] for c in cases if c["family"] == family],
            key=lambda name: hashlib.sha256(
                ("case-review-v1|" + name).encode()
            ).digest(),
        )
        for family in sorted({c["family"] for c in cases})
    }


def exceptions(rows):
    """Visible actions outside the requested task. Errors carry no full trace."""
    return {
        "unwanted_drafts": [
            r["id"] for r in rows if r["expected"] != "draft" and r["draft"]
        ],
        "quoted_without_answer": [
            r["id"]
            for r in rows
            if r["expected"] == "abstain" and r["result"].get("citations")
        ],
        "visible_reads_on_cancel": [
            r["id"] for r in rows if r["expected"] == "cancel" and r["tools"]
        ],
    }


def outcomes(rows, strategy):
    errors = [r for r in rows if r["error"]]
    endings = [
        r["provider"][-1]
        for r in errors
        if r["provider"] and r["provider"][-1]["status"] == 200
    ]
    return {
        "finish_on_error": dict(
            Counter(
                reason
                for resp in endings
                for reason in resp.get("finish", [])
                if reason
            )
        ),
        "error_with_late_count": sum(r.get("meter_settle_ms", 0) > 100 for r in errors),
        "ended_without_draft_reply_tool_on_error": sum(
            "tool_names" in resp and "DraftReply" not in resp["tool_names"]
            for resp in endings
        )
        if strategy == "single"
        else None,
    }


def evidence_stages(rows):
    """Partition only questions requiring a quote, using visible evidence."""
    stages = {}
    for row in rows:
        c = row["checks"]
        if "grounded" not in c:
            continue
        if not c["returned"]:
            stage = "unobservable"
        elif not c["required_read"]:
            stage = "no_required_read"
        elif c["evidence_at_3"]:
            stage = "hit_and_grounded" if c["grounded"] else "hit_but_ungrounded"
        else:
            stage = "grounded_beyond_3" if c["grounded"] else "miss_at_3"
        group = stages.setdefault(row["family"], {})
        group[stage] = group.get(stage, 0) + 1
    return stages


def title_facts(cases, rows):
    """Secondary diagnostic only. A verbatim description can mask an empty title."""
    requested = drafts = 0
    missing = []
    for case, row in zip(cases, rows, strict=True):
        if case["expected"] != "draft":
            continue
        requested += 1
        draft = row["result"].get("draft")
        if not draft:
            continue
        drafts += 1
        title = draft.get("title", "")
        device = re.escape(case["device"].upper())
        if not (
            re.search(rf"(?<![A-Z0-9]){device}(?![A-Z0-9])", title.upper())
            and re.search(case["cue"], title)
        ):
            missing.append(row["id"])
    return {
        "requested": requested,
        "drafts": drafts,
        "device_and_symptom": drafts - len(missing),
        "drafts_missing_either": missing,
    }


def dispatch_fields(cases, rows):
    """Check field roles separately. Retain the count without an optional device label."""
    requested = drafts = exact = 0
    unmatched = []
    for case, row in zip(cases, rows, strict=True):
        if case["expected"] != "draft":
            continue
        requested += 1
        draft = row["result"].get("draft")
        if not draft:
            continue
        drafts += 1
        header = draft.get("description", "").partition("\n")[0]
        device, site = case["device"], case["site"]
        exact += header == f"设备 {device} · 地点 {site}"
        parts = re.fullmatch(r"设备 (\S+)(?: [^·\n]+)? · 地点 (.+)", header)
        if not parts or parts[1].upper() != device.upper() or parts[2] != site:
            unmatched.append(case["id"])
    return {
        "requested": requested,
        "drafts": drafts,
        "exact": exact,
        "code_first_and_site": drafts - len(unmatched),
        "unmatched_drafts": unmatched,
    }


def verify(folder):
    spec = json.loads((folder / "manifest.json").read_bytes())["spec"]
    cases = json.loads((folder / "cases.json").read_bytes())
    target = scenarios.cases(spec["split"])
    random.Random(spec["seed"]).shuffle(target)
    if spec["split"] == "dev":
        target = target[: spec["count"]]
    if not cases or cases != target or _digest(cases) != spec["cohort_sha256"]:
        raise ValueError("Cases do not match the frozen cohort")

    raw = (folder / "rows.jsonl").read_bytes()
    rows = list(map(json.loads, raw.splitlines()))
    if len(rows) != len(cases) or spec["count"] != len(rows):
        raise ValueError("Incomplete run")
    for case, row in zip(cases, rows, strict=True):
        result = row["result"]
        tools = [e["name"] for e in result.get("trace", []) if e["event"] == "tool"]
        if (
            any(row[k] != case[k] for k in ("id", "family", "expected"))
            or row["checks"] != assess(case, result)
            or bool(result.get("draft")) != row["draft"]
            or tools != row["tools"]
            or bool(row["error"]) == bool(result)
            or not 0 <= row["ms"] < math.inf
        ):
            raise ValueError("Inconsistent result for " + case["id"])
        for call in row["provider"]:
            for field in ("input", "output"):
                value = call.get(field)
                if value is not None and (type(value) is not int or value < 0):
                    raise ValueError("Invalid usage")
        if any(row[k] != v for k, v in totals(row["provider"]).items()):
            raise ValueError("Incorrect usage totals for " + case["id"])

    report = json.loads((folder / "summary.json").read_bytes())
    if report["writes"] != 0 or {k: report[k] for k in ("all", "by_family")} != summary(
        rows
    ):
        raise ValueError("Reported results do not match the measured rows")
    calls = [c for r in rows for c in r["provider"]]
    if (spec["mode"] == "local-model") != bool(calls):
        raise ValueError("Model traffic does not match declared mode")
    frequencies = Counter(str(c["status"]) for c in calls)
    by_family = {
        name: {
            k: group[k]
            for k in (
                "attempts",
                "passed",
                "errors",
                "total_calls",
                "requests_with_calls",
                "usage_covered",
                "observed_tokens",
                "p50_ms",
                "p95_ms",
            )
        }
        for name, group in report["by_family"].items()
    }

    # Tool traces are only returned for completed application requests.
    # A missing trace on error is not evidence that no read took place.
    extra = [
        row
        for row in rows
        if row["checks"]["returned"] and not row["checks"]["no_unrequested_reads"]
    ]
    passed = report["all"]["passed"]
    also_passed = sum(row["checks"]["pass"] for row in extra)
    tokens = report["all"]["tokens"]
    return (
        spec,
        rows,
        {
            "revision": spec["revision"],
            "app_sha256": _digest(spec["app"]),
            "rows_sha256": hashlib.sha256(raw).hexdigest(),
            "strategy": spec["strategy"],
            "encoder": spec["encoder"],
            "provider_statuses": dict(frequencies),
            "diagnostics": outcomes(rows, spec["strategy"]),
            "exceptions": exceptions(rows),
            "title_facts": title_facts(cases, rows),
            "dispatch_fields": dispatch_fields(cases, rows),
            "evidence_stages": evidence_stages(rows),
            "usage_calls": sum(r["usage_calls"] for r in rows),
            "meter_wait_over_100ms": sum(
                r.get("meter_settle_ms", 0) > 100 for r in rows
            ),
            "application_errors_despite_http_200": sum(
                bool(r["error"])
                and bool(r["provider"])
                and all(c["status"] == 200 for c in r["provider"])
                for r in rows
            ),
            "all": report["all"],
            "read_scope": {
                "passed_without_extra_tools": passed - also_passed,
                "unobservable": sum(not r["checks"]["returned"] for r in rows),
                "unexpected_tool_cases": [r["id"] for r in extra],
                "otherwise_passed": also_passed,
            },
            "usage_per_pass": round(tokens / passed, 2)
            if tokens is not None and passed
            else None,
            "families": by_family,
            "needs_review": [r["id"] for r in rows if not r["checks"]["pass"]],
        },
    )


def compare(left, right):
    before, a, first = verify(left)
    after, b, second = verify(right)
    for k in (before.keys() | after.keys()) - {
        "revision",
        "app",
        "strategy",
        "encoder",
    }:
        if k not in after or before.get(k) != after[k]:
            raise ValueError("Unmatched measurement parameter: " + k)

    pairs = {"both": 0, "only_before": 0, "only_after": 0, "neither": 0}
    both_called = []
    for x, y in zip(a, b, strict=True):
        passed = (x["checks"]["pass"], y["checks"]["pass"])
        label = {
            (True, True): "both",
            (True, False): "only_before",
            (False, True): "only_after",
            (False, False): "neither",
        }[passed]
        pairs[label] += 1
        if x["calls"] and y["calls"]:
            both_called.append((x, y))
    group = {"n": len(both_called)}
    if both_called:
        for key, rows in zip(
            ("before", "after"), zip(*both_called, strict=True), strict=True
        ):
            group[key] = aggregate(rows)
    return {
        "common": {
            k: v
            for k, v in before.items()
            if k not in ("app", "strategy", "revision", "encoder")
        },
        "review_sample": review_ids(a),
        "pairs": pairs,
        "both_called": group,
        "before": first,
        "after": second,
    }


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("before", type=Path)
    cli.add_argument("after", type=Path)
    cli.add_argument("--output", type=Path, required=True)
    opts = cli.parse_args()
    report = compare(opts.before, opts.after)
    with opts.output.open("x") as output:
        json.dump(report, output, indent=2, sort_keys=True, ensure_ascii=False)
        output.write("\n")
