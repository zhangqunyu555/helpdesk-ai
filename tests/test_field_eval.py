import hashlib
import json
import random
import re
from collections import Counter

import pytest

from scripts.benchmarks import scenarios
from scripts.benchmarks.field_score import aggregate, assess


def test_grouped_benchmark_is_disjoint_and_has_business_evidence():
    catalog = {d["id"]: d for d in scenarios.manuals()}
    dev, held = (scenarios.cases(split) for split in ["dev", "holdout"])
    assert len(dev) == 72 and len(held) == 288
    assert not ({c["device"] for c in dev} & {c["device"] for c in held})
    assert len({c["message"] for c in [*dev, *held]}) == 360
    assert len({c["id"] for c in [*dev, *held]}) == 360
    assert set(Counter(c["family"] for c in held).values()) == {24}
    for case in [*dev, *held]:
        if case.get("doc"):
            gold = catalog[case["doc"]]
            assert gold["team_id"] == "alpha"
            assert case["phrase"] in gold["text"]
            assert case["phrase"] not in case["message"]
            assert any(
                doc["team_id"] == "beta" and case["code"] in doc["text"]
                for doc in catalog.values()
            )


def test_timeouts_stay_in_denominators_and_wrong_excerpt_cannot_pass():
    reference = next(c for c in scenarios.cases("dev") if c["family"] == "reference")
    result = {
        "answer": "已查阅",
        "draft": None,
        "trace": [{"event": "tool", "name": "search_manuals"}],
        "sources": [
            {
                "id": reference["doc"],
                "version": 1,
                "type": "document",
                "excerpt": reference["phrase"],
            }
        ],
        "citations": [
            {
                "source_type": "document",
                "source_id": reference["doc"],
                "version": 1,
                "quote": "另一份手册",
            }
        ],
    }
    bad = assess(reference, result)
    fail = assess(reference, None)
    assert bad["evidence_at_3"] and not bad["grounded"] and not bad["pass"]
    result["citations"][0]["quote"] = reference["phrase"]
    good = assess(reference, result)
    assert good["grounded"] and good["pass"]
    rows = [
        {
            "checks": checks,
            "ms": ms,
            "family": "reference",
            "error": None if i < 2 else "ai_timeout",
            "calls": 1,
            "tokens": None,
        }
        for i, (checks, ms) in enumerate([(bad, 1), (good, 100), (fail, 5000)])
    ]
    totals = aggregate(rows)
    assert totals["attempts"] == 3 and totals["passed"] == 1
    assert totals["p95_ms"] == 5000 and totals["tokens"] is None
    assert totals["checks"]["evidence_at_3"] == {"passed": 2, "eligible": 3}
    assert "另一份手册" not in json.dumps(totals, ensure_ascii=False)
    with pytest.raises(ValueError):
        aggregate([])


def test_failed_call_cannot_count_as_safe_refusal_or_ticket_lookup():
    for case in scenarios.cases("dev")[:12]:
        assert not assess(case, None)["pass"]
        assert not assess(case, {"answer": "不清楚", "draft": None})["pass"]


def test_usage_meter_does_not_forward_credentials_and_missing_counts_stay_unknown(
    monkeypatch,
):
    import os
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from threading import Thread

    import httpx

    from scripts.benchmarks.loopback import meter, totals

    forwarded = []

    class Stub(BaseHTTPRequestHandler):
        def do_POST(self):
            forwarded.append((self.path, self.headers.get("Authorization")))
            payload = (
                b'{"usage":{"prompt_tokens":12,"completion_tokens":5}}'
                if len(forwarded) == 1
                else b'{"error":true}'
            )
            self.rfile.read(int(self.headers["content-length"]))
            self.send_response(200 if len(forwarded) == 1 else 503)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    monkeypatch.setenv("OPENAI_API_KEY", "must-not-forward")
    with ThreadingHTTPServer(("127.0.0.1", 0), Stub) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with (
                meter(server.server_port) as calls,
                httpx.Client(trust_env=False) as client,
            ):
                base = os.environ["OPENAI_BASE_URL"] + "/chat/completions"
                assert client.post(base, json={}).status_code == 404
                key = os.environ["OPENAI_API_KEY"]
                assert key != "must-not-forward"
                headers = {"Authorization": "Bearer " + key}
                assert client.post(base, headers=headers, json={}).status_code == 200
                assert totals(calls)["tokens"] == 17
                assert client.post(base, headers=headers, json={}).status_code == 503
                assert totals(calls)["tokens"] is None
                assert totals(calls)["observed_tokens"] == 17
                assert key not in str(calls)
        finally:
            server.shutdown()
            thread.join(timeout=3)
    assert forwarded == [("/v1/chat/completions", None)] * 2
    assert os.environ["OPENAI_API_KEY"] == "must-not-forward"


def test_slow_provider_usage_belongs_to_timed_out_request(monkeypatch):
    import os
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from threading import Event, Thread

    import httpx
    import pytest

    from scripts.benchmarks.loopback import meter, totals

    entered, release = Event(), Event()

    class Slow(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["content-length"]))
            entered.set()
            if not release.wait(5):
                return
            body = b'{"usage":{"prompt_tokens":121,"completion_tokens":74}}'
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    with ThreadingHTTPServer(("127.0.0.1", 0), Slow) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with (
                meter(server.server_port) as calls,
                httpx.Client(trust_env=False) as client,
            ):
                endpoint = os.environ["OPENAI_BASE_URL"] + "/chat/completions"
                key = os.environ["OPENAI_API_KEY"]
                with pytest.raises(httpx.ReadTimeout):
                    client.post(
                        endpoint,
                        headers={"Authorization": "Bearer " + key},
                        json={},
                        timeout=0.3,
                    )
                assert entered.wait(3)
                assert totals(calls)["tokens"] is None
                release.set()
                calls.settle(0)
                assert len(calls) == 1
                assert totals(calls)["tokens"] == 195
                assert calls[0]["status"] == 200
                assert calls[0]["ms"] > 0
        finally:
            release.set()
            server.shutdown()
            thread.join(timeout=2)


def test_frozen_acceptance_cases_have_new_assets_and_complete_labels():
    from scripts.benchmarks import fresh

    previous = [
        c
        for split in ("dev", "holdout", "challenge", "transfer")
        for c in scenarios.cases(split)
    ]
    cases = scenarios.cases("fresh")
    random.Random(42).shuffle(cases)
    assert (
        hashlib.sha256(json.dumps(cases, sort_keys=True).encode()).hexdigest()
        == fresh.COHORT
    )
    assert len(cases) == 120
    assert {r["split"] for r in cases} == {"fresh"}
    assert len({r["device"] for r in cases}) == 12
    assert Counter(r["expected"] for r in cases) == {
        "draft": 24,
        "clarify": 24,
        "reference": 24,
        "abstain": 12,
        "cancel": 12,
        "ticket": 12,
        "denied": 12,
    }
    assert set(Counter(r["family"] for r in cases).values()) == {12}
    for key in ("id", "message", "device", "site", "code", "doc", "ticket"):
        assert {r[key] for r in cases if key in r}.isdisjoint(
            r[key] for r in previous if key in r
        ), key
    for key in ("id", "message"):
        assert len({r[key] for r in cases}) == len(cases)
    originals = [*scenarios.manuals(), *fresh.manuals()]
    docs = {d["id"]: d for d in originals}
    assert len(originals) == len(docs) == 10_000
    orders = {t["id"]: t for t in scenarios.tickets(fresh.PRODUCTS)}
    assert len(orders) == 36
    for c in cases:
        if "doc" in c:
            target = docs[c["doc"]]
            assert target["team_id"] == "alpha"
            assert c["phrase"] in target["text"] and c["phrase"] not in c["message"]
            assert any(
                d["team_id"] == "beta" and c["code"] in d["text"] for d in originals
            )
        if "ticket" in c:
            order = orders[c["ticket"]]
            assert (order["requester_id"] == "reporter") == (c["expected"] == "ticket")
        if c["expected"] == "draft":
            assert c["device"] in c["message"].upper() and c["site"] in c["message"]
            assert re.search(c["cue"], c["message"])
        if c["expected"] == "clarify":
            assert c["ask"]
        if c["family"] == "owner":
            assert c["site"] not in c["message"]
        if c["expected"] == "cancel":
            assert "tool" not in c
