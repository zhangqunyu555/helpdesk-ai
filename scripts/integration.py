"""Run tests with disposable loopback-only dependencies. Requires Docker, not Compose."""

import argparse
import os
import secrets
import subprocess
import sys
import time
from contextlib import ExitStack, contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from xml.etree import ElementTree

ROOT = Path(__file__).resolve().parents[1]


def docker(*args, env=None, timeout=240):
    return subprocess.run(
        ["docker", *args],
        check=True,
        text=True,
        env=env,
        stdout=subprocess.PIPE,
        timeout=timeout,
    ).stdout.strip()


def provision(stack, image, port, variables=None):
    variables = variables or {}
    flags = [flag for k in variables for flag in ("--env", k)]
    cid = docker(
        "run",
        "-d",
        "--rm",
        "--label",
        "helpdesk.disposable=true",
        "-p",
        f"127.0.0.1::{port}",
        *flags,
        image,
        env={**os.environ, **variables},
    )
    stack.callback(docker, "rm", "--force", "--volumes", cid, timeout=30)
    host = docker("port", cid, str(port))
    if not host.startswith("127.0.0.1:"):
        raise RuntimeError("Test services must only be available on loopback")
    return cid, host


def await_ready(cid, *args):
    for _ in range(90):
        probe = subprocess.run(
            ["docker", "exec", cid, *args], capture_output=True, timeout=20, check=False
        )
        if probe.returncode == 0:
            return
        time.sleep(1)
    raise RuntimeError(f"Service {cid[:12]} did not become ready")


@contextmanager
def dependencies():
    password = secrets.token_hex(16)
    with ExitStack() as stack:
        print("Starting temporary MySQL, Redis and RabbitMQ", flush=True)
        mysql, db = provision(
            stack,
            "mysql:8.4@sha256:40cbe63f35f4ebcf8261d4bf3eceabce8a7d0043fef38b36315206a0c91a60ea",
            3306,
            {
                "MYSQL_ROOT_PASSWORD": password,
                "MYSQL_ROOT_HOST": "%",
                "MYSQL_DATABASE": "helpdesk_test",
            },
        )
        redis, cache = provision(
            stack,
            "redis:7.4-alpine@sha256:7f7d30b7fdd09467bac58198a1f166dd69789d348d4fe859cccb20e0cf287fbe",
            6379,
        )
        rabbit, broker = provision(
            stack,
            "rabbitmq:4-management-alpine@sha256:6d46b6db6905068152b2930d3301ec7a8ab5ed4b287e2c8f57f23c86a338cd5a",
            5672,
            {
                "RABBITMQ_DEFAULT_USER": "test_user",
                "RABBITMQ_DEFAULT_PASS": password,
            },
        )
        # Use TCP; MySQL's temporary initialization server only uses a socket.
        entry = (
            'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" mysql --protocol=TCP -uroot -h127.0.0.1'
        )
        await_ready(mysql, "sh", "-c", entry + ' -e "SELECT 1"')
        docker(
            "exec",
            mysql,
            "sh",
            "-c",
            entry
            + ' -e "CREATE DATABASE confirmation_test; CREATE DATABASE migration_test;"',
        )
        await_ready(redis, "redis-cli", "ping")
        await_ready(rabbit, "rabbitmq-diagnostics", "-q", "check_running")
        await_ready(rabbit, "rabbitmq-diagnostics", "-q", "check_port_connectivity")
        base = f"mysql+pymysql://root:{password}@{db}"
        yield {
            "MYSQL_TEST_URL": base + "/helpdesk_test?charset=utf8mb4",
            "CONFIRMATION_MYSQL_TEST_URL": base + "/confirmation_test?charset=utf8mb4",
            "MIGRATION_MYSQL_TEST_URL": base + "/migration_test?charset=utf8mb4",
            "REDIS_TEST_URL": f"redis://{cache}/14",
            "RABBITMQ_TEST_URL": f"amqp://test_user:{password}@{broker}/%2F",
        }


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--all", action="store_true", help="also run the offline tests")
    args = cli.parse_args()
    with dependencies() as urls:
        scopes = [] if args.all else ["tests/integration"]
        with TemporaryDirectory(prefix="desk-results-") as folder:
            report = Path(folder) / "suite.xml"
            result = subprocess.call(
                [
                    sys.executable,
                    "-m",
                    "pytest",
                    "-q",
                    "-rs",
                    "--junitxml",
                    str(report),
                    *scopes,
                ],
                cwd=ROOT,
                env={**os.environ, **urls},
            )
            if result:
                return result
            suite = ElementTree.parse(report)
            if not suite.findall(".//testcase") or suite.findall(".//skipped"):
                raise SystemExit(
                    "Integration run is incomplete. Refusing to pass an empty or skipped suite."
                )
            return 0


if __name__ == "__main__":
    raise SystemExit(main())
