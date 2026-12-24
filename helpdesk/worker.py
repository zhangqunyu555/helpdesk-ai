"""Run `python -m helpdesk.worker --mode local --once` for a local queue drain."""

import argparse
import json
import os
import time
from pathlib import Path

from dotenv import load_dotenv
from pika.exceptions import AMQPError
from sqlalchemy.exc import SQLAlchemyError

from helpdesk.config import database_target, is_demo
from helpdesk.jobs import DEFAULT_QUEUE, RabbitBroker, drain_local, publish_pending
from helpdesk.store import Store


def run_cycle(store, broker, mode, limit):
    if mode == "local":
        return drain_local(store, limit)
    result = {}
    if mode in ("both", "publish"):
        result["published"] = publish_pending(store, broker.publish, limit)
    if mode in ("both", "consume"):
        consumed = 0
        for _ in range(limit):
            if broker.consume_one(store) is None:
                break
            consumed += 1
        result["consumed"] = consumed
    return result


def _close(broker):
    if broker:
        try:
            broker.close()
        except (AMQPError, OSError):
            pass  # Already disconnected: unacknowledged messages are redelivered.


def main():
    load_dotenv(Path(__file__).resolve().parents[1] / ".env", override=False)
    parser = argparse.ArgumentParser(description="Helpdesk document import worker")
    parser.add_argument(
        "--mode", choices=("both", "publish", "consume", "local"), default="both"
    )
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--limit", type=int, default=20)
    args = parser.parse_args()
    if not 1 <= args.limit <= 1000:
        parser.error("--limit must be between 1 and 1000")
    default_file = Path(__file__).resolve().parents[1] / "data/private/helpdesk.db"
    demo = is_demo()
    if not demo and args.mode == "local":
        parser.error("Local SQL drain requires APP_ENV=demo")
    target = database_target()
    if not target:
        default_file.parent.mkdir(parents=True, exist_ok=True)
    database_url = target or f"sqlite:///{default_file}"
    broker_url = os.environ.get("RABBITMQ_URL")
    if args.mode != "local" and not broker_url:
        parser.error(
            "RABBITMQ_URL is required; use --mode local for the SQL-only runner"
        )
    store, broker, consecutive_failures = None, None, 0
    next_purge = 0
    try:
        while True:
            try:
                if store is None:
                    store = Store(database_url, initialize=demo)
                if not demo and not store.ready():
                    raise SQLAlchemyError("Database not ready")
                if time.monotonic() >= next_purge:
                    erased = store.memory.purge(100)
                    next_purge = time.monotonic() + (1 if erased == 100 else 30)
                    if erased:
                        print(json.dumps({"expired_slots": erased}), flush=True)
                if args.mode != "local" and broker is None:
                    broker = RabbitBroker(
                        broker_url, os.environ.get("RABBITMQ_QUEUE", DEFAULT_QUEUE)
                    )
                result = run_cycle(store, broker, args.mode, args.limit)
                if args.once or any(result.values()):
                    print(json.dumps(result, ensure_ascii=False), flush=True)
                consecutive_failures = 0
                if args.once:
                    break
                if broker:
                    broker.connection.process_data_events(time_limit=1)
                else:
                    time.sleep(1)
            except (AMQPError, SQLAlchemyError, OSError):
                if args.once:
                    raise
                # Reconnect transports without discarding SQL outbox entries.
                # A repeated delivery is handled by process_event's SQL state.
                _close(broker)
                broker = None
                consecutive_failures += 1
                wait = min(2 ** min(consecutive_failures, 5), 30)
                print(
                    json.dumps(
                        {"error": "DEPENDENCY_UNAVAILABLE", "retry_in_seconds": wait}
                    ),
                    flush=True,
                )
                time.sleep(wait)
    finally:
        _close(broker)
        if store:
            store.engine.dispose()


if __name__ == "__main__":
    main()
