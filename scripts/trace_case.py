"""Trace one synthetic repair report from a fake AI draft to a durable receipt."""

import argparse
import json
import sqlite3
import tempfile
from pathlib import Path

from local_demo import configure_demo


def run(client, audit):
    def login(name):
        response = client.post(
            "/auth/login", json={"username": name, "password": "DemoPass123!"}
        )
        response.raise_for_status()
        return {"Authorization": "Bearer " + response.json()["access_token"]}

    user, peer = login("alpha-user"), login("alpha-peer")
    rows = []

    def send(label, method, path, expected, headers=user, **kwargs):
        response = client.request(method, path, headers=headers, **kwargs)
        if response.status_code != expected:
            raise RuntimeError(f"{label} 预期 {expected}，得到 {response.status_code}")
        # Separate read-only connection, with no reliance on the HTTP response for counts.
        tickets, receipts, ticket_id = audit.execute(
            "SELECT count(*), (SELECT count(*) FROM receipts), min(id) FROM tickets"
        ).fetchone()
        data = response.json()
        rows.append(
            {
                "step": label,
                "status": expected,
                "http_id": response.headers["X-Request-ID"],
                "tickets": tickets,
                "receipts": receipts,
                "ticket_id": ticket_id,
                "error": data.get("detail"),
            }
        )
        return data

    draft = send(
        "报修生成草稿",
        "POST",
        "/ai/draft",
        200,
        json={"message": "前台 A100 无法联网，错误码 E42。请引用手册原文。"},
    )["draft"]
    path = f"/drafts/{draft['id']}"
    send("同组他人查看", "GET", path, 404, peer)
    updated = send(
        "补充位置",
        "PATCH",
        path,
        200,
        json={
            "expected_version": draft["version"],
            "title": draft["title"],
            "description": draft["description"] + " 位置在一层。",
        },
    )
    old = {"expected_version": draft["version"]}
    new = {"expected_version": updated["version"]}
    confirm = path + "/confirm"
    key = user | {"Idempotency-Key": "submit-v2"}
    send(
        "旧版确认",
        "POST",
        confirm,
        409,
        user | {"Idempotency-Key": "submit-v1"},
        json=old,
    )
    first = send("首次确认", "POST", confirm, 201, key, json=new)
    retry = send("原样重试", "POST", confirm, 200, key, json=new)
    send("同键改版本", "POST", confirm, 409, key, json=old)
    current = send("仅查状态", "GET", path, 200)
    if not (
        first["id"] == retry["id"] == current["ticket_id"] == rows[-1]["ticket_id"]
        and rows[-1]["tickets"] == rows[-1]["receipts"] == 1
    ):
        raise RuntimeError("响应与数据库观察不一致")
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="desk-trace-") as temp:
        configure_demo(temp)
        from fastapi.testclient import TestClient

        from main import app

        with TestClient(app) as client:
            db = (Path(temp) / "desk.db").as_uri()
            audit = sqlite3.connect(f"{db}?mode=ro", uri=True)
            try:
                rows = run(client, audit)
            finally:
                audit.close()
    if args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=2))
        return
    print("真实 FastAPI 进程内请求 · 独立 SQLite 查询 · 模型模拟 · 临时数据已清理")
    for r in rows:
        print(
            f"{r['status']}   工单 {r['tickets']}   回执 {r['receipts']}   "
            f"请求 {r['http_id'][:8]}   {r['step']}  {r['error'] or ''}"
        )
    print("首次确认、重试、状态与 SQL 指向同一工单", rows[-1]["ticket_id"])


if __name__ == "__main__":
    main()
