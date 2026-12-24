"""Fail early on unsafe settings. Never include secret values in startup errors."""

import os
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError


def is_demo():
    value = os.getenv("APP_ENV", "production")
    if value not in ("demo", "production"):
        raise RuntimeError("APP_ENV must be demo or production")
    return value == "demo"


def database_target(override=None):
    url = override or os.getenv("DATABASE_URL")
    if not is_demo():
        try:
            parsed = make_url(url or "")
            valid = (
                parsed.drivername == "mysql+pymysql"
                and parsed.host
                and parsed.username
                and parsed.password
                and parsed.database
            )
        except (ValueError, ArgumentError):
            valid = False
        if not valid:
            raise RuntimeError(
                "Set DATABASE_URL to a dedicated MySQL database using mysql+pymysql"
            )
    return url


@dataclass(frozen=True)
class Settings:
    demo: bool
    seed: bool
    ai_mode: str
    database_url: str | None = field(repr=False)
    secret: str | None = field(repr=False)
    redis_url: str | None = field(repr=False)
    metrics_token: str | None = field(repr=False)

    @classmethod
    def load(cls, database_url=None, jwt_secret=None, demo_password=None):
        demo = is_demo()
        database_url = database_target(database_url)
        secret = jwt_secret or os.getenv("JWT_SECRET")
        redis_url = os.getenv("REDIS_URL")
        metrics = os.getenv("METRICS_TOKEN")
        seed = os.getenv("SEED_DEMO", "1" if demo else "0")
        if seed not in ("0", "1"):
            raise RuntimeError("SEED_DEMO must be 0 or 1")
        mode = os.getenv("AI_MODE", "fake" if demo else "off")
        if mode not in ("fake", "off", "langchain"):
            raise RuntimeError("Unsupported AI_MODE")
        if not demo:
            if seed == "1" or demo_password or os.getenv("DEMO_PASSWORD"):
                raise RuntimeError("Demo accounts are forbidden in production")
            if not secret or len(secret) < 32 or len(set(secret)) < 8:
                raise RuntimeError(
                    "Set a random JWT_SECRET with at least 32 characters"
                )
            if metrics and (
                len(metrics) < 32 or metrics == secret or not metrics.isascii()
            ):
                raise RuntimeError(
                    "METRICS_TOKEN must be a separate random ASCII credential"
                )
            if (
                not redis_url
                or urlsplit(redis_url).scheme not in ("redis", "rediss")
                or not urlsplit(redis_url).hostname
            ):
                raise RuntimeError("Set REDIS_URL for shared admission limits")
            if mode == "fake":
                raise RuntimeError("Use AI_MODE=off or configure AI_MODE=langchain")
            if mode == "langchain":
                if not all(
                    os.getenv(k, "").strip() for k in ("OPENAI_MODEL", "OPENAI_API_KEY")
                ):
                    raise RuntimeError("Missing OPENAI_MODEL or OPENAI_API_KEY")
                base = os.getenv("OPENAI_BASE_URL")
                if base and (
                    urlsplit(base).scheme != "https" or not urlsplit(base).hostname
                ):
                    raise RuntimeError("OPENAI_BASE_URL must use HTTPS")
        return cls(demo, seed == "1", mode, database_url, secret, redis_url, metrics)
