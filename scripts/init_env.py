"""Generate fresh values for one isolated Compose project. Never overwrite secrets."""

import os
import secrets
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def generate():
    values = {
        key: secrets.token_hex(32)
        for key in (
            "DESK_MYSQL_ROOT",
            "DESK_MIGRATION_PASSWORD",
            "DESK_DB_PASSWORD",
            "DESK_REDIS_PASSWORD",
            "DESK_MQ_PASSWORD",
            "DESK_JWT_SECRET",
            "DESK_METRICS_TOKEN",
        )
    }
    values.update(
        DESK_PORT="8080",
        DESK_AI_MODE="off",
        DESK_OPENAI_BASE_URL="",
        DESK_OPENAI_API_KEY="",
        DESK_OPENAI_MODEL="",
    )
    return values


def write(path, values):
    with open(
        path, "x", encoding="utf-8", opener=lambda p, f: os.open(p, f, 0o600)
    ) as handle:
        handle.writelines(f"{name}={value}\n" for name, value in values.items())


if __name__ == "__main__":
    try:
        write(ROOT / ".env", generate())
    except FileExistsError:
        raise SystemExit(".env already exists. Kept it unchanged.") from None
    print("Created .env with fresh local credentials. Do not commit or share it.")
