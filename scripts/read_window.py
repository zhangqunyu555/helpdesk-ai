"""Internal ASGI probe. Sent to each disposable API image by restore_drill.py."""

import hashlib
import json
import logging
import sys
import time


def read_window(password):
    from fastapi.testclient import TestClient

    from main import app

    logging.disable(logging.INFO)
    with TestClient(app) as http:

        def login(name):
            auth = http.post(
                "/auth/login", json={"username": name, "password": password}
            )
            auth.raise_for_status()
            return {"Authorization": "Bearer " + auth.json()["access_token"]}

        reporter, agent = login("r00000"), login("a00")

        def single(kind, i):
            slot = 2 * i
            q = f"A{100 + slot} E{1000 + slot}" if kind == "exact" else "网络中断"
            start = time.perf_counter()
            r = (
                http.get("/api/tickets/summary", headers=agent)
                if kind == "summary"
                else http.post(
                    "/api/manuals/search", headers=reporter, json={"query": q}
                )
            )
            elapsed = round((time.perf_counter() - start) * 1000, 3)
            r.raise_for_status()
            data = r.json()
            if kind == "summary":
                if not data["open"] or not data["mine"]:
                    raise ValueError("Empty summary")
                facts = data
            else:
                facts = [
                    [
                        doc[k]
                        for k in (
                            "id",
                            "version",
                            "excerpt_start",
                            "excerpt_end",
                            "excerpt",
                        )
                    ]
                    for doc in data["sources"]
                ]
                if not facts or (kind == "exact" and facts[0][0] != f"guide{slot:05d}"):
                    raise ValueError("Wrong or empty top result")
            digest = hashlib.sha256(
                json.dumps(facts, sort_keys=True).encode()
            ).hexdigest()
            return [elapsed, digest]

        groups = {"summary": [], "exact": [], "generic": []}
        for i in range(21):
            for label, items in groups.items():
                record = single(label, i)
                if i:
                    items.append(record)
        return groups


if __name__ == "__main__":
    if sys.argv[1:] != ["--disposable"]:
        raise SystemExit("Run scripts/restore_drill.py")
    print(json.dumps(read_window(sys.stdin.readline().strip())))
