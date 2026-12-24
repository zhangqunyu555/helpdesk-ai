"""A test-only HTTPS bridge has no remote host option or persistent credentials."""

import json
import ssl
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event

import httpx
import pytest

from scripts.local_provider import provider


def test_provider_is_loopback_authenticated_tls_and_uses_only_temporary_files(tmp_path):
    with provider(tmp_path) as (env, metrics):
        context = ssl.create_default_context(cafile=env["SSL_CERT_FILE"])
        base = env["OPENAI_BASE_URL"]
        assert base.startswith("https://127.0.0.1:")
        payload = {"messages": [{"role": "user", "content": "{}"}]}
        auth = {"Authorization": "Bearer " + env["OPENAI_API_KEY"]}
        with httpx.Client(
            verify=context, trust_env=False, base_url=base, timeout=5
        ) as client:
            assert client.post("chat/completions", json=payload).status_code == 404
            assert client.post("other", headers=auth, json=payload).status_code == 404
            assert metrics.snapshot()["offered"] == 0
            metrics.capacity = 1
            arrived = Event()
            release = Event()

            def pause(_):
                arrived.set()
                assert release.wait(4)

            metrics.pause = pause
            with ThreadPoolExecutor(2) as threads:
                pending = threads.submit(
                    client.post, "chat/completions", json=payload, headers=auth
                )
                try:
                    assert arrived.wait(3)
                    busy = client.post("chat/completions", json=payload, headers=auth)
                    assert (
                        busy.status_code == 429 and busy.headers["Retry-After"] == "2"
                    )
                finally:
                    release.set()
                success = pending.result(5)
                assert success.status_code == 200
                assert (
                    json.loads(success.json()["choices"][0]["message"]["content"])[
                        "device"
                    ]
                    == "X33"
                )
        snapshot = metrics.snapshot()
        assert snapshot["accepted"] == snapshot["limited"] == 1
        assert snapshot["active"] == 0 and snapshot["peak"] == 1
        assert env["OPENAI_API_KEY"] not in str(snapshot)
        assert not list(tmp_path.rglob("*.key"))
    assert not Path(env["SSL_CERT_FILE"]).exists()


@pytest.mark.parametrize("value", ["https://example.org", 88, 65536, True])
def test_provider_only_forwards_to_explicit_non_privileged_loopback_port(
    tmp_path, value
):
    with pytest.raises(ValueError), provider(tmp_path, port=value):
        pytest.fail("Unexpected model target")


@pytest.mark.parametrize("script", ["cluster_eval.py", "draft_replay.py"])
def test_cannot_select_two_archived_applications_for_one_measurement(tmp_path, script):
    import subprocess
    import sys

    path = Path(__file__).resolve().parents[1] / "scripts" / script
    result = subprocess.run(
        [
            sys.executable,
            str(path),
            "--before",
            "--after",
            "--output",
            str(tmp_path / "attempt"),
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 2 and "not allowed with argument" in result.stderr
    assert not (tmp_path / "attempt").exists()
