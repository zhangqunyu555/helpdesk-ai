"""Use a clean subprocess so that even an inherited application config is ignored."""

import json
import os
import subprocess
import sys
from pathlib import Path


def test_training_trace_uses_private_db_and_distinguishes_replay_from_conflict(
    tmp_path,
):
    trap = tmp_path / "private.db"
    command = Path(__file__).parents[1] / "scripts/trace_case.py"
    response = subprocess.run(
        [sys.executable, "-B", str(command), "--json"],
        check=False,
        capture_output=True,
        text=True,
        timeout=30,
        cwd=tmp_path,
        env={
            **os.environ,
            "DATABASE_URL": f"sqlite:///{trap}",
            "AI_MODE": "invalid",
            "REDIS_URL": "invalid",
            "JWT_SECRET": "invalid",
        },
    )
    assert response.returncode == 0, response.stderr
    assert not trap.exists()
    rows = json.loads(response.stdout)
    assert [r["status"] for r in rows] == [200, 404, 200, 409, 201, 200, 409, 200]
    assert [r["tickets"] for r in rows] == [0, 0, 0, 0, 1, 1, 1, 1]
    assert [r["receipts"] for r in rows] == [0, 0, 0, 0, 1, 1, 1, 1]
    assert rows[4]["ticket_id"] == rows[5]["ticket_id"] == rows[7]["ticket_id"]
    assert rows[4]["ticket_id"] and rows[4]["http_id"] != rows[5]["http_id"]
    assert "DemoPass" not in response.stdout and "Bearer " not in response.stdout
    assert rows[6]["error"] == "IDEMPOTENCY_KEY_REUSED"
