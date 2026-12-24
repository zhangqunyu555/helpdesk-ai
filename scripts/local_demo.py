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


def configure_demo(temp, *, model_port=None):
    for key in list(os.environ):
        if key.startswith(
            ("OPENAI_", "LANGCHAIN_", "LANGSMITH_", "BGE_")
        ) or key.lower() in ("http_proxy", "https_proxy", "all_proxy"):
            del os.environ[key]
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
    if model_port is not None:
        if type(model_port) is not int or not 1024 <= model_port <= 65535:
            raise ValueError("Use a local model port above 1023")
        os.environ.update(
            AI_MODE="langchain",
            AI_GUARDED_ONLY="1",
            OPENAI_MODEL="default_model",
            OPENAI_API_KEY="local-only",
            OPENAI_BASE_URL=f"http://127.0.0.1:{model_port}/v1",
            NO_PROXY="127.0.0.1,localhost",
        )


def demo_index(store, temp, directory):
    """Encode only the seeded demo. Never attach a production snapshot to demo IDs."""
    from helpdesk.embeddings import BGE, Index, build, pages

    encoder = BGE(directory)
    target = Path(temp) / "manuals"
    build(pages(store.engine), encoder, target)
    return Index(encoder, target)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--port", type=int, default=0, help="0 selects a free loopback port"
    )
    parser.add_argument(
        "--model-port",
        type=int,
        help="Opt in to a trusted OpenAI-compatible model on 127.0.0.1",
    )
    parser.add_argument(
        "--encoder",
        type=Path,
        help="Local BGE model folder. Run using Python with requirements-semantic.txt.",
    )
    args = parser.parse_args()
    if args.encoder is not None:
        args.encoder = args.encoder.resolve()
        if not (args.encoder / "model.safetensors").is_file():
            parser.error("--encoder needs a local model.safetensors")
    if not 0 <= args.port <= 65535:
        parser.error("invalid port")
    if not (ROOT / "frontend/dist/index.html").is_file():
        parser.error("first build the client with npm --prefix frontend run build")
    python = ROOT / ".venv/bin/python"
    if not args.encoder and Path(sys.prefix) != ROOT / ".venv" and python.is_file():
        os.execv(
            str(python),
            [str(python), "-B", str(Path(__file__).resolve()), *sys.argv[1:]],
        )
    with tempfile.TemporaryDirectory(prefix="desk-demo-") as temp:
        configure_demo(temp, model_port=args.model_port)
        import uvicorn

        from main import app

        if args.encoder:
            os.environ.update(
                HF_HUB_OFFLINE="1",
                TOKENIZERS_PARALLELISM="false",
                TRANSFORMERS_OFFLINE="1",
            )
            app.state.store.semantic = demo_index(app.state.store, temp, args.encoder)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", args.port))
            server = uvicorn.Server(
                uvicorn.Config(
                    app, log_level="error", access_log=False, proxy_headers=False
                )
            )
            print(f"http://127.0.0.1:{sock.getsockname()[1]}/", flush=True)
            print(
                "临时 SQLite · "
                + ("本机推理" if args.model_port else "模拟模型")
                + (" · 语义与关键词检索" if args.encoder else " · 关键词检索")
                + " · 退出后清空。按 Control+C 结束。",
                flush=True,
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
