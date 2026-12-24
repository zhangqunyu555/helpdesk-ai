"""Keep even main.app's import-time demo initialization away from local data."""

import os
from tempfile import TemporaryDirectory

_test_directory = TemporaryDirectory(prefix="helpdesk-tests-")
os.environ["DATABASE_URL"] = f"sqlite:///{_test_directory.name}/default.db"
os.environ["JWT_SECRET"] = "test-only-signing-key-not-for-production-0001"
os.environ["AI_MODE"] = "fake"
os.environ["SEED_DEMO"] = "1"
os.environ["DEMO_PASSWORD"] = "DemoPass123!"

os.environ["GRAPH_CHECKPOINT_PATH"] = f"{_test_directory.name}/graph.sqlite"
os.environ["REDIS_URL"] = ""
os.environ["OTEL_EXPORTER_OTLP_ENDPOINT"] = ""

os.environ["APP_ENV"] = "demo"
os.environ["PYTHON_DOTENV_DISABLED"] = "1"
os.environ["RABBITMQ_URL"] = ""
os.environ["LANGSMITH_TRACING"] = "false"
os.environ["LANGCHAIN_TRACING_V2"] = "false"

os.environ.pop("BGE_MODEL_DIR", None)
os.environ.pop("BGE_SNAPSHOT", None)

os.environ.pop("AI_GUARDED_ONLY", None)
