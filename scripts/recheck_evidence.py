"""Offline replay of the project's synthetic evidence. Does not start a model or a database."""

import argparse
import hashlib
import json
import re
import sys
import tempfile
from collections import Counter
from pathlib import Path
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "scripts")]
from scripts.benchmarks.load import percentile, stats
from scripts.field_report import compare
from scripts.load_report import matching, report
from scripts.restore_drill import compare_reads, plan_report


def extract(source, folder):
    seen = set()
    with ZipFile(source) as records:
        entries = records.infolist()
        if (
            not 1 <= len(entries) <= 512
            or sum(item.file_size for item in entries) > 256 * 1024**2
        ):
            raise ValueError("Unexpected evidence size")
        for item in entries:
            if not re.fullmatch(r"[a-z0-9-]+/[a-z0-9-]+\.jsonl?", item.filename):
                raise ValueError("Unexpected archive member")
            name, filename = item.filename.split("/")
            out = folder / name
            out.mkdir(exist_ok=True)
            with (out / filename).open("xb") as dst:
                dst.write(records.read(item))
            seen.add(name)
    return seen


def check(condition):
    if not condition:
        raise ValueError("Measurements do not agree with reported outcomes")


def header_matches(rows):
    """A correct description can still have an imprecise dispatch header."""
    from scripts.benchmarks.scenarios import PRODUCTS

    counts = {"resume": 0, "retype": 0, "profile": 0}
    for i, episode in enumerate(rows):
        product = PRODUCTS[i]
        check(episode["device"] == product.device)
        for item in episode["actions"]:
            action = item["action"]
            if action not in counts:
                continue
            site = f"B{100 + i}" if action == "profile" else product.site
            title = (item.get("draft") or {}).get("description", "").partition("\n")[0]
            counts[action] += title == f"设备 {product.device} · 地点 {site}"
    return counts


def mixed_dispatch(rows):
    """Extra, post-hoc measure. Keep the original text/citation score intact."""
    exact = passed = 0
    mismatch = []
    for row in rows:
        if not row["saved"]:
            continue
        task = row["case"]
        # The measured record joins the title, a newline, and the description.
        header = row["text"].partition("\n")[2].partition("\n")[0]
        if header == f"设备 {task['device']} · 地点 {task['site']}":
            exact += 1
            passed += int(row["ok"])
        else:
            mismatch.append(row["i"])
    return {
        "precise_headers": exact,
        "passed_with_precise_header": passed,
        "saved_mismatch_indices": mismatch,
    }


def visit_overlap(sessions):
    """All clients share a clock, but each logs inflight only for its own visit."""
    requests, spans = [], []
    for visit in sessions:
        rows = visit["rows"]
        check(rows)
        end = 0
        for row in rows:
            # 'at' is recorded in seconds to six decimals. Compare in microseconds.
            start = round(row["at"] * 1_000_000)
            duration = round(row["ms"] * 1_000)
            check(duration > 0 and start >= end - 1)
            end = start + duration
            requests.extend(((start, 1), (end, -1)))
        spans.extend(((round(rows[0]["at"] * 1_000_000), 1), (end, -1)))

    def peak(events):
        active = high = 0
        # Half-open intervals: a completion at t precedes a start at t.
        for _, change in sorted(events):
            active += change
            high = max(active, high)
        return high

    return {"requests": peak(requests), "sessions": peak(spans)}


def serial_blocks(trials):
    """Time eight complete serial flows through the following dashboard reply."""
    from scripts.counter_cost import BLOCK, TOTAL, WARM
    from scripts.counter_cost import stats as cost_stats

    pooled, samples = [], []
    for trial in trials:
        blocks, seen, end = [], set(), 0
        for j, view in enumerate(trial["views"]):
            first = j * BLOCK
            rows = [
                s for t in trial["tickets"][first : first + BLOCK] for s in t["steps"]
            ]
            rows.append(view["row"])
            for row in rows:
                rid = row["request_id"]
                check(rid and rid not in seen)
                seen.add(rid)
                start = round(row["at"] * 1_000_000)
                # Both start times are rounded to microseconds. Allow one tick.
                check(start >= 0 and start >= end - 1)
                end = start + round(row["ms"] * 1000)
            if first >= WARM:
                blocks.append((end - round(rows[0]["at"] * 1_000_000)) / 1000)
        check(len(blocks) == (TOTAL - WARM) // BLOCK)
        pooled.extend(blocks)
        samples.append({"position": trial["position"], **cost_stats(blocks)})
    return {"pooled": cost_stats(pooled), "trials": samples}


def verify_run(folder):
    name = folder.name

    def read(file):
        return json.loads((folder / (file + ".json")).read_bytes())

    if name == "quote-review":
        from scripts.benchmarks.fresh import MODEL
        from scripts.quote_review import RULES, cohort
        from scripts.quote_review import report as quote_report

        spec = read("manifest")
        check(spec["model_tag"] == MODEL and spec["synthetic"])
        check(spec["mode"] == "local-model" and spec["strategy"] == "isolated_review")
        check(spec["rules_sha256"] == hashlib.sha256(RULES.encode()).hexdigest())
        result = quote_report(cohort(folder.parent), read("rows"))
        check(result == read("summary"))
        return {"revision": spec["revision"], **result}

    if name.startswith("counts-"):
        from scripts.counter_cost import BLOCK, REVISIONS, TOTAL, WARM, analyze

        _, scale, side = name.split("-")
        spec = read("manifest")
        check(spec["scale"] == scale and spec["revision"] == REVISIONS[side])
        check(spec["replicas"] == 1 and spec["model"] == "off")
        check((spec["flow_count"], spec["warm"], spec["block"]) == (TOTAL, WARM, BLOCK))
        trials = read("rows")
        result = analyze(trials, scale, side)
        check(result == read("summary"))
        result["serial_blocks"] = serial_blocks(trials)
        result["manifest"] = {k: v for k, v in spec.items() if k != "application_files"}
        return result
    if name.startswith(("pair-", "soak-", "gateway-")):
        result = report(folder)
        if name.startswith(("gateway-stress-", "gateway-client-")):
            check("saves" in result)
        return result
    if name in ("before-large", "after-large", "before-std2", "after-standard"):
        return report(folder, pilot=True)
    summary = read("summary")
    if name.startswith("memory-"):
        rows = read("rows")
        check(len({r["device"] for r in rows}) == len(rows) == summary["cases"] == 30)
        check(summary["database"] == {"drafts": 120, "tickets": 0})
        for key, n in summary["results"].items():
            check(sum(r[key] for r in rows) == n)
        for key, item in summary["latency"].items():
            check(
                item
                == {f"p{p}": percentile([r[key] for r in rows], p) for p in (50, 95)}
            )
    elif name in ("continuation", "continuation-tuned", "continuation-final"):
        from scripts.continuation import audit

        check(summary["cases"] == 30 and summary["mode"] == "local-model")
        check(summary["processes"] == 2 and summary["synthetic"])
        episodes = read("rows")
        audit(episodes, summary)
        summary["header_matches"] = header_matches(episodes)
    elif name.startswith("manual-replay-"):
        from scripts.manual_replay import analyze as manual_results

        rows = read("rows")
        check(manual_results(**rows) == summary)
        env = read("manifest")
        check(
            env["replicas"] == 2
            and env["model"] == "off"
            and env["rounds"] * 2 == summary["pairs"]
        )
        summary["manifest"] = {k: v for k, v in env.items() if k != "application_files"}
    elif name.startswith("draft-replay-"):
        from scripts.draft_replay import validate

        validate(read("rows"), summary)
    elif name.startswith("visits-"):
        from scripts.benchmarks.visits import SEED, analyze

        setup = summary["manifest"]
        check(setup["seed"] == SEED and setup["gateway"] and setup["replicas"] == 2)
        sessions = read("rows")
        analysis = analyze(sessions, setup["scale"], setup["visitors"])
        check(all(summary[k] == v for k, v in analysis.items()))
        summary["peak_overlap"] = visit_overlap(sessions)
        sql = summary["sql"]
        check(sql["tickets"] == sql["sources"] == sql["confirmed"] == sql["receipts"])
        check(
            not sql["broken_links"]
            and sql["resolved"] >= analysis["paths"]["report"]["completed"]
        )
    elif name.startswith("recovery-"):
        check(set(summary["results"]) == {"api", "db", "redis", "rabbit"})
        for service, row in summary["results"].items():
            raw = read(service)
            check(len(raw["outage"]) == summary["seconds"] * summary["rate"])
            check(stats(raw["outage"]) == row["during_outage"])
            check(stats(raw["probes"]) == row["background_reads"])
            for key, route in (("read", "detail"), ("write", "confirm")):
                check(
                    stats([r for r in raw["outage"] if r["route"] == route]) == row[key]
                )
            check(row["reconciled"] == row["write"]["sent"] == 24)
        check(summary["unique_tickets"] == 97)
        check(
            summary["sql"]
            == {
                "tickets": 97,
                "sources": 97,
                "receipts": 97,
                "confirmed": 97,
                "events": 97,
                "manuals": 8,
                "jobs": 8,
            }
        )
    elif name.startswith("semantic-"):
        from scripts.semantic_eval import summarize

        rows = read("rows")
        from scripts.benchmarks import scenarios

        modes = {"lexical", "hybrid"}
        families = {"grounded", "reference", "semantic"}
        cohort = {
            (method, case["id"]): case
            for method in modes
            for case in scenarios.cases(summary["split"])
            if case["family"] in families
        }
        check(set(summary["measurements"]) == modes)
        check(
            len(cohort) == len(rows)
            and set(cohort) == {(r["mode"], r["id"]) for r in rows}
        )
        for r in rows:
            case = cohort[r["mode"], r["id"]]
            check(case["family"] == r["family"] and len(r["candidates"]) <= 3)
            if r["rank"] is not None:
                check(
                    1 <= r["rank"] <= len(r["candidates"])
                    and r["candidates"][r["rank"] - 1][0] == case["doc"]
                )
        for method, groups in summary["measurements"].items():
            check(set(groups) == families | {"all"})
            for label, group in groups.items():
                data = [
                    r
                    for r in rows
                    if r["mode"] == method and label in ("all", r["family"])
                ]
                check(group == summarize(data))
    elif name.startswith("combined-"):
        from scripts.combined import check_observations, verify_window

        raw = read("rows")
        check_observations(summary, raw["observations"])
        check(summary["synthetic"] and summary["mode"] == "local-model")
        expected = verify_window(raw, summary["seconds"])
        summary["dispatch"] = mixed_dispatch(raw["ai"])
        check(all(summary[k] == v for k, v in expected.items()))
        sql = summary["sql"]
        check(sql["tickets"] == sql["sources"] == sql["receipts"] == sql["confirmed"])
        check(not sql["broken_links"] and summary["pending_drafts"] >= summary["saved"])
    elif name.startswith("cluster-"):
        check_cluster(read("rows"), summary)
    elif name.startswith("upgrade-"):
        data = read("sequential")
        check(compare_reads(data["before"], data["after"]) == summary["sequential"])
        check(
            plan_report(data["before"]["plans"], data["after"]["plans"])
            == summary["plans"]
        )
        check(
            summary["rollback_read_and_replay"]
            and summary["rollback_peer_denied"]
            and summary["replay_after_upgrade"]
        )
        check(
            summary["upgraded_tables_matched"] == summary["restored_tables_matched"] > 0
        )
    else:
        raise ValueError("Unknown experiment: " + name)
    return summary


def check_cluster(data, summary):
    # An aggregate count can hide a missing user if someone else was retried twice.
    rows = data["generations"]
    burst = [r for r in rows if r["stage"] == "burst"]
    paced = [r for r in rows if r["stage"] == "paced"]
    expected = {
        (w, i)
        for w in range(1, summary["rounds"] + 1)
        for i in range(summary["offered_per_round"])
    }
    check(len(rows) == len(burst) + len(paced))
    check(len(burst) == len(data["searches"]) == len(expected))
    check({(r["wave"], r["index"]) for r in burst} == expected)
    rejected = [r for r in burst if not r["ok"]]
    check(len(paced) == len(rejected) and all(r["ok"] for r in paced))
    check(
        {(r["wave"], r["index"]) for r in rejected}
        == {(r["wave"], r["index"]) for r in paced}
    )
    check(summary["rejections"] == dict(Counter(r["reason"] for r in rejected)))
    for r in rows:
        check(r["server"] == r["index"] % summary["processes"])
        check(r["ok"] == (r["status"] == 200))
    for r in rejected:
        check(
            (r["status"], r["reason"], r["retry_after"])
            in {(429, "AI_CLUSTER_BUSY", "1"), (503, "ai_generation_failed", None)}
        )
    check(all(r["ok"] and r["status"] == 200 for r in data["searches"]))
    for key, records in (
        ("burst", burst),
        ("paced", paced),
        ("read_only_search", data["searches"]),
    ):
        check(stats(records) == summary[key])
    used = [r["tokens"] for r in rows if r["tokens"] is not None]
    check(len(used) == summary["rows_with_usage"])
    check(
        summary["measured_tokens"]
        == (sum(used) if summary["mode"] == "local-model" else None)
    )
    provider = summary["provider"]
    check(
        not provider["failed"]
        and provider["offered"] == provider["limited"] + provider["accepted"]
    )
    check(
        provider["accepted"] >= len(expected)
        and summary["peak_accepted_at_provider"] <= summary["provider_limit"]
    )
    check(
        set(summary["sql"])
        == {
            "tickets",
            "drafts",
            "distinct_sources",
            "receipts",
            "ticket_events",
            "confirmed",
        }
    )
    check(set(summary["sql"].values()) == {1 + len(expected)})


def validate_pairs(results):
    phases = ["continuation", "continuation-tuned", "continuation-final"]
    for i, name in enumerate(phases[1:], 1):
        if name not in results:
            continue
        check(all(prior in results for prior in phases[:i]))
        a, b = results[phases[0]], results[name]
        check(all(b["revision"] != results[prior]["revision"] for prior in phases[:i]))
        check(
            all(
                a[key] == b[key]
                for key in ("harness", "model", "mode", "processes", "cases")
            )
        )
    for label in (
        "pair",
        "pair-standard",
        "counts-standard",
        "counts-large",
        "soak-40",
        "gateway-peak",
        "gateway-stress",
        "manual-replay",
    ):
        left, right = label + "-before", label + "-after"
        if left in results or right in results:
            check({left, right} <= results.keys())
            matching(results[left]["manifest"], results[right]["manifest"])
    pools = ("gateway-client-shared", "gateway-client-slots")
    if any(k in results for k in pools):
        check(all(k in results for k in pools))
        left, right = (results[k]["manifest"] for k in pools)
        check(left["client_pool"] == "shared" and right["client_pool"] == "slots")
        check(left["gateway"] and left["revision"] == right["revision"])
        check(left["application_files_sha256"] == right["application_files_sha256"])
        matching({**left, "client_pool": "slots"}, right)
    if "visits-before" in results or "visits-after" in results:
        check({"visits-before", "visits-after"} <= results.keys())
        matching(
            *(
                {
                    k: v
                    for k, v in results["visits-" + side]["manifest"].items()
                    if k != "application_files"
                }
                for side in ("before", "after")
            )
        )
    for comparison, keys in (
        ("memory", ("setup", "cases")),
        (
            "draft-replay-scripted",
            ("processes", "mode", "model", "provider_limit", "harness"),
        ),
        (
            "draft-replay-local",
            ("processes", "mode", "model", "provider_limit", "harness"),
        ),
        (
            "combined",
            (
                "processes",
                "seconds",
                "rate",
                "provider_limit",
                "model",
                "mode",
                "synthetic",
                "harness",
                "seed_tickets",
                "seed_manuals",
                "observer_timeout_s",
            ),
        ),
        (
            "cluster-local",
            (
                "harness",
                "processes",
                "mode",
                "model",
                "provider_limit",
                "rounds",
                "offered_per_round",
            ),
        ),
        (
            "cluster-scripted",
            (
                "harness",
                "processes",
                "mode",
                "synthetic_burst_delay_s",
                "provider_limit",
                "rounds",
                "offered_per_round",
            ),
        ),
    ):
        a, b = comparison + "-before", comparison + "-after"
        if comparison == "combined":
            history = [a, b]
            for name in ("combined-fixed", "combined-final"):
                if name in results:
                    check(all(k in results for k in history))
                    check(
                        results[name]["revision"]
                        not in {results[k]["revision"] for k in history}
                    )
                    check(all(results[name][k] == results[b][k] for k in keys))
                history.append(name)
        if a in results or b in results:
            check(a in results and b in results)
            check(all(results[a][k] == results[b][k] for k in keys))


def check_revision_pair(group, left, right):
    if group != "field-transfer" and not group.startswith(
        ("field-rerun-", "field-release-", "field-symptom-", "field-label-")
    ):
        return
    check(left["encoder"] and left["encoder"] == right["encoder"])
    check(left["mode"] == right["mode"] == "local-model")
    check(left["strategy"] == right["strategy"] == "guarded")
    check(left["split"] == right["split"] == group.rsplit("-", 1)[1])
    check(left["app"].keys() == right["app"].keys())
    changed = {k for k, v in left["app"].items() if right["app"][k] != v}
    if group == "field-transfer":
        check(changed == {"embeddings.py"})
    else:
        check(changed == {"guarded.py"})


def check_fresh(before, after):
    from scripts.benchmarks import fresh

    for item in (before, after):
        check(item["split"] == "fresh" and item["mode"] == "local-model")
        check(
            item["model_tag"] == fresh.MODEL and item["cohort_sha256"] == fresh.COHORT
        )
    check(
        before["app_sha256"] == fresh.BASELINE
        and after["app_sha256"] == fresh.CANDIDATE
    )
    check(before["strategy"] == "single" and before["encoder"] is None)
    check(after["strategy"] == "guarded" and after["encoder"] == fresh.ENCODER)


def reproduce(folder, names):
    results = {}
    controls = {
        "control-single-bge": "field-dev-after",
        "control-guarded-lexical": "field-dev-after",
        "control-fresh-single-bge": "field-fresh-after",
        "control-fresh-guarded-lexical": "field-fresh-after",
    }
    for name in sorted(names):
        if name in controls:
            check(controls[name] in names)
            paired = compare(folder / name, folder / controls[name])
            a, b = paired["before"], paired["after"]
            check(a["app_sha256"] == b["app_sha256"] and a["revision"] == b["revision"])
            check(b["strategy"] == "guarded" and b["encoder"])
            if name.endswith("single-bge"):
                check(a["strategy"] == "single" and a["encoder"] == b["encoder"])
            else:
                check(a["strategy"] == b["strategy"] and not a["encoder"])
            results[name] = paired
        elif name.startswith(("field-release-", "field-symptom-", "field-label-")):
            split = name.rsplit("-", 1)[1]
            control = f"field-rerun-{split}-after"
            if name.startswith(("field-symptom-", "field-label-")):
                control = (
                    "field-fresh-after"
                    if split == "fresh"
                    else f"field-release-{split}"
                )
            check(control in names)
            phases = (folder / control, folder / name)
            check_revision_pair(
                name,
                *(
                    json.loads((phase / "manifest.json").read_bytes())["spec"]
                    for phase in phases
                ),
            )
            results[name] = compare(*phases)
        elif name.startswith("field-"):
            group = name.rsplit("-", 1)[0]
            if group not in results:
                phases = [
                    folder / (group + "-" + suffix) for suffix in ("before", "after")
                ]
                check_revision_pair(
                    group,
                    *(
                        json.loads((phase / "manifest.json").read_bytes())["spec"]
                        for phase in phases
                    ),
                )
                results[group] = compare(*phases)
                if group == "field-fresh":
                    paired = results[group]
                    check_fresh(
                        paired["common"] | paired["before"],
                        paired["common"] | paired["after"],
                    )
        else:
            results[name] = verify_run(folder / name)
    validate_pairs(results)
    return results


def check_role_replay(record, cases):
    rows = record["results"]
    check(len(rows) == len(cases) and {r["id"] for r in rows} == set(cases))
    check(record["tickets"] == 0 and record["model_calls"] > 0)
    saved = 0
    for row in rows:
        case = cases[row["id"]]
        check(row["confirmation"] == f"设备编号是 {case['device']}。")
        for key in ("first", "plain", "resumed"):
            step = row[key]
            if not step.get("saved"):
                check(not step.get("fields") and not step.get("roles_match"))
                continue
            saved += 1
            check(type(step.get("roles_match")) is bool)
            fields = step.get("fields") or {}
            check(
                all(
                    v in case["message"] or v == "[nonliteral]" for v in fields.values()
                )
            )
            check(
                step["roles_match"]
                == (fields == {k: case[k] for k in ("site", "device")})
            )
    check(record["drafts"] == saved)


def check_locations(record):
    from scripts.inspect_resume import location_cases, location_pass

    cases = location_cases()
    rows = record["results"]
    check(record["cases"] == cases)
    check(len(rows) == len(cases))
    check(record["drafts"] == sum(r["saved"] for r in rows))
    check(record["tickets"] == 0)
    check(record["model_calls"] == sum(r["calls"] for r in rows))
    for case, row in zip(cases, rows, strict=True):
        check(row["id"] == case["id"] and row["ok"] == location_pass(case, row))
        check(row["calls"] > 0 and row["tokens"] > 0 and row["ms"] > 0)
        check(
            all(
                text in case["message"] or text == "[nonliteral]"
                for text in (row["fields"] or {}).values()
            )
        )


def check_supplements(base):
    from scripts.inspect_plan import examples, profile_examples
    from scripts.inspect_resume import CASES

    def load(name):
        data = json.loads((base / (name + ".json")).read_bytes())
        check(data["synthetic"] and re.fullmatch("[a-f0-9]{40}", data["revision"]))
        return data

    examples_by_id = examples()
    cases = {k: examples_by_id[k] for k in CASES}
    diagnostic = load("field-diagnosis")
    check({r["id"] for r in diagnostic["results"]} == set(examples_by_id))
    before = load("field-locations-before")
    after = load("field-locations-after")
    check(before["revision"] != after["revision"])
    check(before["script_sha256"] == after["script_sha256"])
    for record in (before, after):
        check(record["model"] == diagnostic["model"])
        check_locations(record)
    punctuation = load("field-punctuation")
    check(punctuation["model"] == diagnostic["model"])
    source = profile_examples("punctuation")
    check([row["id"] for row in punctuation["results"]] == list(source))
    for item in punctuation["results"]:
        check(item["calls"] > 0)
        if item["matches_except_final_stop"]:
            check(
                item["extracted"]["symptom"] == "[nonliteral]"
                and "symptom" in item["blocked"]
            )
    profile = load("field-profile")
    check(profile["model"] == diagnostic["model"])
    for mode in ("joined", "separate"):
        source = profile_examples(mode)
        check([item["id"] for item in profile[mode]] == list(source))
        for item in profile[mode]:
            text = source[item["id"]]["message"]
            check(item["calls"] > 0)
            check(
                all(
                    v in text or v == "[nonliteral]" for v in item["extracted"].values()
                )
            )
    for label in (
        "field-repair",
        "field-roles-before",
        "field-roles-after",
        "field-roles-tuned",
        "field-roles-literal",
        "field-roles-dispatch",
    ):
        record = load(label)
        check(record["model"] == diagnostic["model"])
        if label == "field-repair":
            check(
                {r["id"] for r in record["results"]} == set(cases)
                and not record["tickets"]
            )
        else:
            check_role_replay(record, cases)
    for name in ("browser", "browser-hybrid", "browser-confirmed", "browser-final"):
        item = load(name)
        check(item["model"] == diagnostic["model"])
        check_browser(name, item["result"])


def check_browser(name, result):
    check(
        result["confirms"] == 1
        and result["resolved"]
        and result["history"]
        and not result["frontendErrors"]
    )
    a, b = result["steps"]
    check(a["blockers"] and not a["saved"] and b["saved"] and b["citations"])
    generations = [a, b]
    if name != "browser":
        check([r["method"] for r in result["searches"]] == ["hybrid", "lexical"])
        check(
            all(
                not r["model_calls"] and r["first"] == "alpha-network"
                for r in result["searches"]
            )
        )
        check(result["reference"]["citations"] and not result["reference"]["saved"])
        generations.append(result["reference"])
    if name == "browser-final":
        spot = result.get("spot")
        check(
            spot
            and spot["warning"]
            == "以下为相近手册的候选原文，请先核对设备型号和故障现象。"
        )
        clarify, label = spot["clarify"], spot["label"]
        check(
            clarify["issue"] == "请说明实际观察到的故障现象。"
            and clarify["blockers"] == 1
            and not clarify["saved"]
        )
        check(label["saved"] and not label["blockers"] and label["original_in_editor"])
        check(
            label["header"] == "设备 R801 盘点手持机 · 地点 库区 B206"
            and label["title"].startswith("R801 盘点手持机 · ")
            and "清单变空" in label["title"]
        )
        generations.extend([clarify, label])
    check(
        all(
            step["tokens"] > 0
            and step["model_calls"] > 0
            and step["api_ms"] > 0
            and step["browser_ms"] > 0
            for step in generations
        )
    )
    if name in {"browser-confirmed", "browser-final"}:
        check(
            result.get("dispatch")
            == {
                "header": "设备 A100 · 地点 二楼会议室",
                "events": 3,
                "unchanged": True,
            }
        )


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument(
        "--extract", type=Path, help="Also leave raw JSON in a new local folder"
    )
    cli.add_argument(
        "--sources",
        action="store_true",
        help="Also compare recorded file digests with local Git history (full clone)",
    )
    opt = cli.parse_args()
    base = ROOT / "docs" / "evidence"
    index = json.loads((base / "index.json").read_bytes())
    path = base / "measurements.zip"
    with path.open("rb") as stream:
        check(hashlib.file_digest(stream, "sha256").hexdigest() == index["sha256"])
    with tempfile.TemporaryDirectory(prefix="replay-desk-") as tmp:
        directory = opt.extract or Path(tmp)
        if opt.extract:
            directory.mkdir(exist_ok=False, parents=True)
        names = extract(path, directory)
        check(names == set(index["runs"]))
        computed = reproduce(directory, names)
        check(set(computed) == set(index["reports"]))
        for name, value in computed.items():
            check(json.loads((base / "runs" / (name + ".json")).read_bytes()) == value)
            print("ok", name)
        check_supplements(base)
        if opt.sources:
            from scripts.source_check import check_catalog

            catalog = json.loads((base / "sources.json").read_bytes())
            app, driver = check_catalog(directory, names, catalog)
            print(
                f"Matched {len(catalog['matched'])} runs ({app} application, {driver} driver files)"
            )
            print("Unmatched:", *catalog["unmatched"])
            print("No source digests:", *catalog["no_digests"])
        print(
            f"Verified {len(names)} runs against {len(computed)} reports and checked supplemental examples"
        )


if __name__ == "__main__":
    main()
