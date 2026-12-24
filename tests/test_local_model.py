"""The demo never borrows a developer's provider credentials or tracing endpoint."""

import json
import os
import subprocess
import sys
from pathlib import Path


def test_demo_local_provider_is_explicit_and_loopback_only(tmp_path):
    root = Path(__file__).resolve().parents[1]
    for port in [None, 9802]:
        result = subprocess.run(
            [
                sys.executable,
                "-c",
                (
                    "from scripts.local_demo import configure_demo;import os,sys,json;configure_demo(sys.argv[1],model_port=json.loads(sys.argv[2]));"
                    "print(json.dumps([os.environ.get(n) for n in ('AI_MODE','OPENAI_BASE_URL','OPENAI_API_KEY','OPENAI_ORG_ID','OPENAI_PROXY','LANGSMITH_API_KEY','BGE_MODEL_DIR')]))"
                ),
                str(tmp_path),
                json.dumps(port),
            ],
            cwd=root,
            env={
                **os.environ,
                "OPENAI_BASE_URL": "https://remote.invalid",
                "OPENAI_API_KEY": "placeholder",
                "OPENAI_PROXY": "remote",
                "OPENAI_ORG_ID": "org",
                "BGE_MODEL_DIR": "private",
                "LANGSMITH_API_KEY": "other",
            },
            text=True,
            capture_output=True,
            check=True,
        )
        mode, url, key, *rest = json.loads(result.stdout)
        assert mode == ("langchain" if port else "fake")
        assert url == (f"http://127.0.0.1:{port}/v1" if port else None)
        assert not any(rest)
        assert (key == "local-only") if port else (key is None)
