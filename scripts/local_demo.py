"""Start a fresh local copy of the real FastAPI app and the built React client."""

import argparse
import os
import secrets
import socket
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def configure_demo(temp):
    sys.path.insert(0, str(ROOT))
    os.chdir(ROOT)
    os.environ.update(
        APP_ENV="demo",
        AI_MODE="fake",
        SEED_DEMO="1",
        DEMO_WORKER="1",
        DEMO_PASSWORD="DemoPass123!",
        DATABASE_URL=f"sqlite:///{temp}/desk.db",
        GRAPH_CHECKPOINT_PATH=f"{temp}/graph.sqlite",
        JWT_SECRET=secrets.token_urlsafe(48),
        PYTHON_DOTENV_DISABLED="1",
        LANGSMITH_TRACING="false",
        LANGCHAIN_TRACING_V2="false",
        REDIS_URL="",
        RABBITMQ_URL="",
        OTEL_EXPORTER_OTLP_ENDPOINT="",
    )
    for var in ("OPENAI_API_KEY", "LANGCHAIN_API_KEY", "LANGSMITH_API_KEY"):
        os.environ.pop(var, None)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--port", type=int, default=0, help="0 selects a free loopback port"
    )
    args = parser.parse_args()
    if not 0 <= args.port <= 65535:
        parser.error("invalid port")
    if not (ROOT / "frontend/dist/index.html").is_file():
        parser.error("first build the client with npm --prefix frontend run build")
    python = ROOT / ".venv/bin/python"
    if Path(sys.prefix) != ROOT / ".venv" and python.is_file():
        os.execv(
            str(python),
            [str(python), "-B", str(Path(__file__).resolve()), *sys.argv[1:]],
        )
    with tempfile.TemporaryDirectory(prefix="desk-demo-") as temp:
        configure_demo(temp)
        import uvicorn

        from main import app

        with socket.socket() as sock:
            sock.bind(("127.0.0.1", args.port))
            server = uvicorn.Server(
                uvicorn.Config(
                    app, log_level="error", access_log=False, proxy_headers=False
                )
            )
            print(f"http://127.0.0.1:{sock.getsockname()[1]}/", flush=True)
            print(
                "临时 SQLite · 模拟模型 · 退出后清空。按 Control+C 结束。", flush=True
            )
            # Only use the temporary SQL queue. Compose uses the real broker worker.
            with subprocess.Popen(
                [sys.executable, "-B", "-m", "helpdesk.worker", "--mode", "local"],
                stdout=subprocess.DEVNULL,
            ) as worker:
                try:
                    server.run(sockets=[sock])
                except KeyboardInterrupt:
                    pass
                finally:
                    worker.terminate()
                    try:
                        worker.wait(timeout=4)
                    except subprocess.TimeoutExpired:
                        worker.kill()


if __name__ == "__main__":
    main()
