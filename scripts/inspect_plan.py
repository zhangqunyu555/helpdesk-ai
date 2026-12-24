"""Re-run only structured extraction and incident checks on eight synthetic examples.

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


def explain(message, plan):
    def literals(values):
        return {
            key: value if value in message else "[nonliteral]"
            for key in guarded.QUESTIONS
            for value in [getattr(values, key)]
        }

    aligned = guarded._align_device(plan, message, None)
    issues = guarded._blockers(aligned, message, None, [message])
    return {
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


async def inspect(port):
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
        for key, case in examples().items():
            budget = RunBudget()
            first = len(calls)
            message = case["message"]
            try:
                with tracing_context(enabled=False):
                    plan = await guarded._ask(
                        model,
                        guarded.Plan,
                        guarded.PLAN_RULES,
                        {"message": message},
                        budget,
                        [],
                        None,
                    )
                result = explain(message, plan)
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
    opt = cli.parse_args()
    if not 1024 <= opt.port <= 65535:
        cli.error("Expected a loopback port above 1023")
    print(json.dumps(asyncio.run(inspect(opt.port)), ensure_ascii=False, indent=2))
