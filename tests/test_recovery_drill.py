import asyncio

import httpx
import pytest

from scripts.resilience import reconcile, summarize


def test_lost_confirm_response_is_replayed_twice_with_original_key():
    seen = []

    async def check(request):
        seen.append((request.url.path, request.headers["idempotency-key"]))
        return httpx.Response(200, json={"id": "one", "source_draft_id": "sample"})

    async def run():
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(check), base_url="http://127.0.0.1"
        ) as api:
            return await reconcile(api, ["sample"])

    assert asyncio.run(run()) == {"one"}
    assert seen == [("/drafts/sample/confirm", "confirm-sample")] * 2
    assert (
        summarize(
            [
                {"status": "timeout", "ms": 1000, "ok": False},
                {"status": 200, "ms": 10, "ok": True},
            ]
        )["ok"]
        == 1
    )


def test_replay_with_two_distinct_tickets_must_fail_the_experiment():
    ids = iter(["one", "two"])

    async def mismatch(_):
        return httpx.Response(200, json={"id": next(ids), "source_draft_id": "sample"})

    async def run():
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(mismatch), base_url="http://127.0.0.1"
        ) as api:
            await reconcile(api, ["sample"])

    with pytest.raises(RuntimeError):
        asyncio.run(run())
