"""Re-run only structured extraction and incident checks on fixed synthetic examples.

This is a fresh, deliberately selected diagnostic. It never reads a user's
ticket, calls a business tool, or logs free-form model text.
"""

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from helpdesk import guarded
from helpdesk.ai_service import RunBudget
from helpdesk.errors import DomainError
from scripts.benchmarks import scenarios
from scripts.benchmarks.loopback import meter


def examples():
    selected = {
        "v01-notes",
        "v04-notes",
        "v05-notes",
        "v04-mixed",
        "v01-mixed",
        "v01-partials",
        "v04-partials",
        "02-ready",
    }
    return {
        c["id"]: c
        for split in ("challenge", "dev")
        for c in scenarios.cases(split)
        if c["id"] in selected
    }


def profile_examples(mode):
    """Selected observed misses and controls, fixed across replays."""
    diagnostic = mode == "punctuation"
    indices = (1, 10, 11, 14) if diagnostic else (14, 3, 19)
    areas = ("B",) if diagnostic else ("B", "A")
    cases = {}
    for i in indices:
        product = scenarios.PRODUCTS[i]
        for prefix in areas:
            area = f"{prefix}{100 + i}"
            text = f"{product.symptom}。请帮忙写报修草稿。"
            message = f"本次选用设备 {product.device}，位置 {area}。\n{text}"
            cases[f"{product.device}-{area}"] = {
                "message": message,
                "latest": message if mode == "joined" else text,
            }
    return cases


def explain(message, plan, *, latest=None):
    def literals(values):
        return {
            key: value if value in message else "[nonliteral]"
            for key in guarded.QUESTIONS
            for value in [getattr(values, key)]
        }

    aligned = guarded._align_device(plan, message, None)
    issues = guarded._blockers(aligned, message, None, [message])
    result = {
        "action": plan.action,
        "extracted": literals(plan),
        "missing": plan.missing,
        "conflict": plan.conflict,
        "aligned": literals(aligned),
        "blocked": [
            key for key, question in guarded.QUESTIONS.items() if question in issues
        ],
        "other_blockers": len(set(issues) - set(guarded.QUESTIONS.values())),
    }
    if latest is not None:
        # Measure raw planner output, before any symptom correction.
        first, stop, _ = latest.strip().partition("。")
        result["matches_except_final_stop"] = bool(
            first and stop and plan.symptom == first + "."
        )
    return result


async def inspect(port, profiles=None):
    records = []
    with meter(port) as calls:
        from langchain_openai import ChatOpenAI
        from langsmith import tracing_context

        # Match the planner's sampling and output limits in ai_service.py.
        model = ChatOpenAI(
            model="default_model",
            base_url=os.environ["OPENAI_BASE_URL"],
            api_key=os.environ["OPENAI_API_KEY"],
            temperature=0,
            max_tokens=420,
            timeout=20,
            max_retries=0,
        )
        cases = profile_examples(profiles) if profiles else examples()
        for key, case in cases.items():
            budget = RunBudget()
            first = len(calls)
            message = case["message"]
            rules, data = guarded.planning_input(
                message, None, case.get("latest", message)
            )
            try:
                with tracing_context(enabled=False):
                    plan = await guarded._ask(
                        model,
                        guarded.Plan,
                        rules,
                        data,
                        budget,
                        [],
                        None,
                    )
                result = explain(
                    message,
                    plan,
                    latest=case["latest"] if profiles == "punctuation" else None,
                )
            except DomainError as error:
                result = {"error": error.code}
            await asyncio.to_thread(calls.settle, first)
            if budget.model_calls != len(calls) - first or any(
                c["status"] != 200 for c in calls[first:]
            ):
                raise RuntimeError("Incomplete provider response")
            records.append({"id": key, "calls": budget.model_calls, **result})
    return records


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument(
        "--port", required=True, type=int, help="Trusted model on 127.0.0.1"
    )
    cli.add_argument(
        "--profiles",
        choices=("joined", "separate", "punctuation"),
        help="Compare six inputs with/without a distinct user turn, or diagnose four sentence endings",
    )
    opt = cli.parse_args()
    if not 1024 <= opt.port <= 65535:
        cli.error("Expected a loopback port above 1023")
    print(
        json.dumps(
            asyncio.run(inspect(opt.port, opt.profiles)), ensure_ascii=False, indent=2
        )
    )
