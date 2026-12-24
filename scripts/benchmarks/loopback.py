"""Local non-streaming evaluation transport. No remote endpoints or saved HTTP bodies."""

import http.client
import json
import os
import secrets
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MAX_BODY = 2_000_000


class Calls(list):
    """Wait for the local meter after application timeouts, outside response latency."""

    def __init__(self):
        super().__init__()
        self.changed = threading.Condition()

    def finish(self, item, started):
        with self.changed:
            item["ms"] = round((time.perf_counter() - started) * 1000, 2)
            self.changed.notify_all()

    def settle(self, first):
        with self.changed:
            if not self.changed.wait_for(
                lambda: all("ms" in item for item in self[first:]), timeout=100
            ):
                raise TimeoutError(
                    "Local meter did not settle. Check inference before resuming."
                )


@contextmanager
def meter(port):
    """Count usage even when schema validation fails after a provider responds.

    The evaluation runner issues cases serially. A list entry is assigned before
    forwarding, so a timeout never shifts an earlier call onto a later case.
    """
    credential = secrets.token_urlsafe(32)
    calls = Calls()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            if (
                self.path != "/v1/chat/completions"
                or self.headers.get("Authorization") != "Bearer " + credential
            ):
                self.send_error(404)
                return
            size = int(self.headers.get("Content-Length") or "0")
            if not 0 < size <= MAX_BODY:
                self.send_error(413)
                return
            info = {"status": "transport_error", "input": None, "output": None}
            calls.append(info)
            start = time.perf_counter()
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=90)
            try:
                payload = self.rfile.read(size)
                conn.request(
                    "POST", self.path, payload, {"Content-Type": "application/json"}
                )
                res = conn.getresponse()
                raw = res.read(MAX_BODY + 1)
                if len(raw) > MAX_BODY:
                    raise ValueError("Model response too large")
                info["status"] = res.status
                if res.status == 200:
                    decoded = json.loads(raw)
                    usage = decoded.get("usage") or {}
                    if all(
                        type(usage.get(k)) is int and usage[k] >= 0
                        for k in ("prompt_tokens", "completion_tokens")
                    ):
                        info.update(
                            input=usage["prompt_tokens"],
                            output=usage["completion_tokens"],
                        )
                    info["tool_names"] = [
                        item.get("function", {}).get("name")
                        for choice in decoded.get("choices", [])
                        for item in choice.get("message", {}).get("tool_calls", [])
                        or []
                    ]
                    info["finish"] = [
                        choice.get("finish_reason")
                        for choice in decoded.get("choices", [])
                    ]
                self.send_response(res.status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
            except (ValueError, OSError, http.client.HTTPException):
                try:
                    self.send_error(502)
                except OSError:
                    pass
            finally:
                conn.close()
                calls.finish(info, start)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        old = dict(os.environ)
        try:
            for name in list(os.environ):
                if name.startswith(
                    ("LANGSMITH_", "LANGCHAIN_", "OPENAI_")
                ) or name.lower() in ("http_proxy", "https_proxy", "all_proxy"):
                    del os.environ[name]
            os.environ.update(
                AI_MODE="langchain",
                OPENAI_MODEL="default_model",
                OPENAI_API_KEY=credential,
                OPENAI_BASE_URL=f"http://127.0.0.1:{server.server_port}/v1",
                NO_PROXY="127.0.0.1,localhost",
                PYTHON_DOTENV_DISABLED="1",
                LANGSMITH_TRACING="false",
                LANGCHAIN_TRACING_V2="false",
            )
            yield calls
        finally:
            server.shutdown()
            thread.join(timeout=2)
            os.environ.clear()
            os.environ.update(old)


def totals(calls):
    known = [
        c for c in calls if c.get("input") is not None and c.get("output") is not None
    ]
    inputs = sum(c["input"] for c in known)
    outputs = sum(c["output"] for c in known)
    return {
        "calls": len(calls),
        "observed_input_tokens": inputs,
        "observed_output_tokens": outputs,
        "observed_tokens": inputs + outputs,
        "tokens": inputs + outputs if len(calls) == len(known) else None,
        "usage_calls": len(known),
    }
