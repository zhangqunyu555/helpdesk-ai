"""Ephemeral HTTPS model fixture for the isolated two-process capacity drill."""

import http.client
import ipaddress
import json
import secrets
import ssl
import tempfile
import threading
import time
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

HOST = "127.0.0.1"
LIMIT = 2_000_000


def _certificate(directory):
    """The two clients trust only this temporary fixture via SSL_CERT_FILE."""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, HOST)])
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(now + timedelta(hours=2))
        .add_extension(
            x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address(HOST))]),
            critical=False,
        )
        .sign(key, hashes.SHA256())
    )
    public = directory / "fixture.pem"
    private = directory / "fixture.key"
    public.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    private.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(public, private)
    private.unlink()
    return public, ctx


def _scripted(payload):
    last = json.loads(payload)["messages"][-1]["content"]
    missing = "地点还没确定" in last and "实验室" not in last
    plan = {
        "action": "clarify" if missing else "report",
        "device": "X33",
        "site": "" if missing else "实验室",
        "symptom": "频繁断网",
        "missing": ["site"] if missing else [],
        "conflict": False,
        "lookup": "手册" in last,
    }
    # No synthetic token counts or model-quality claims.
    return 200, json.dumps(
        {
            "id": "synthetic-plan",
            "object": "chat.completion",
            "model": "default_model",
            "created": int(time.time()),
            "choices": [
                {
                    "index": 0,
                    "finish_reason": "stop",
                    "message": {
                        "role": "assistant",
                        "content": json.dumps(plan, ensure_ascii=False),
                    },
                }
            ],
        }
    ).encode()


class Provider:
    """Count pressure at the simulated provider boundary without logging payloads."""

    def __init__(self, port):
        self.port = port
        self.capacity = 2
        self.lock = threading.Lock()
        self.active = self.peak = self.accepted = self.limited = self.failed = 0
        self.pause = time.sleep
        self.delay = 0
        self.reply_timeout = 55
        self._observations = []
        self._usage = {"reported": 0, "unreported": 0, "input": 0, "output": 0}

    def record_usage(self, data):
        # Count upstream completions independently of client or application success.
        try:
            body = json.loads(data)
            usage = body["usage"]
            prompt, completion = usage["prompt_tokens"], usage["completion_tokens"]
        except (KeyError, ValueError, TypeError):
            prompt = completion = None
        with self.lock:
            if all(type(v) is int and v >= 0 for v in (prompt, completion)):
                self._usage["reported"] += 1
                self._usage["input"] += prompt
                self._usage["output"] += completion
            else:
                self._usage["unreported"] += 1
                return {
                    "input": None,
                    "output": None,
                    "finish": "unknown",
                    "tool_calls": 0,
                }
        choices = body.get("choices")
        choice = (
            choices[0]
            if isinstance(choices, list) and choices and isinstance(choices[0], dict)
            else {}
        )
        msg = choice.get("message")
        calls = msg.get("tool_calls") if isinstance(msg, dict) else None
        finish = choice.get("finish_reason")
        return {
            "input": prompt,
            "output": completion,
            "finish": finish
            if finish in ("stop", "length", "tool_calls", "content_filter")
            else "unknown",
            "tool_calls": len(calls) if isinstance(calls, list) else 0,
        }

    def observations(self):
        with self.lock:
            return sorted(
                (dict(row) for row in self._observations), key=lambda r: r["sequence"]
            )

    def usage(self):
        with self.lock:
            return dict(self._usage)

    def snapshot(self):
        with self.lock:
            return {
                "offered": self.accepted + self.limited,
                "peak": self.peak,
                "accepted": self.accepted,
                "limited": self.limited,
                "failed": self.failed,
                "active": self.active,
            }

    def infer(self, payload):
        with self.lock:
            if self.active >= self.capacity:
                self.limited += 1
                return 429, b'{"error":{"message":"fixture at capacity"}}'
            self.accepted += 1
            sequence = self.accepted
            self.active += 1
            self.peak = max(self.peak, self.active)
        started = time.perf_counter()
        sample = {"sequence": sequence, "outcome": "invalid"}
        try:
            if self.port is None:
                self.pause(self.delay)
                return _scripted(payload)
            # Strip all request headers, including the fixture credential.
            conn = http.client.HTTPConnection(
                HOST, self.port, timeout=self.reply_timeout
            )
            try:
                conn.request(
                    "POST",
                    "/v1/chat/completions",
                    payload,
                    {"Content-Type": "application/json"},
                )
                reply = conn.getresponse()
                data = reply.read(LIMIT + 1)
                if reply.status != 200 or len(data) > LIMIT:
                    raise ValueError("Unexpected loopback response")
                sample.update(self.record_usage(data), outcome="completed")
                return reply.status, data
            finally:
                conn.close()
        except (ValueError, KeyError, OSError, http.client.HTTPException) as exc:
            if isinstance(exc, TimeoutError):
                sample["outcome"] = "timeout"
            elif isinstance(exc, OSError):
                sample["outcome"] = "connection"
            with self.lock:
                self.failed += 1
            return 502, b'{"error":{"message":"local inference failed"}}'
        finally:
            with self.lock:
                self.active -= 1
                if self.port is not None:
                    sample["ms"] = round((time.perf_counter() - started) * 1000, 3)
                    self._observations.append(sample)


@contextmanager
def provider(parent, *, port=None):
    if port is not None and (type(port) is not int or not 1024 <= port <= 65535):
        raise ValueError("Use a local model port above 1023")
    password = secrets.token_urlsafe(32)
    service = Provider(port)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            if (
                self.path != "/v1/chat/completions"
                or self.headers.get("Authorization") != "Bearer " + password
            ):
                self.send_error(404)
                return
            size = int(self.headers.get("Content-Length") or "0")
            if not 0 < size <= LIMIT:
                self.send_error(413)
                return
            code, reply = service.infer(self.rfile.read(size))
            try:
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                if code == 429:
                    self.send_header("Retry-After", "2")
                self.send_header("Content-Length", str(len(reply)))
                self.end_headers()
                self.wfile.write(reply)
            except OSError:
                pass  # The application may have timed out first.

    with (
        tempfile.TemporaryDirectory(dir=parent, prefix="local-tls-") as directory,
        ThreadingHTTPServer((HOST, 0), Handler) as server,
    ):
        cert, ctx = _certificate(Path(directory))
        server.socket = ctx.wrap_socket(
            server.socket, server_side=True, do_handshake_on_connect=False
        )
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield (
                {
                    "OPENAI_API_KEY": password,
                    "OPENAI_MODEL": "default_model",
                    "OPENAI_BASE_URL": f"https://{HOST}:{server.server_port}/v1",
                    "SSL_CERT_FILE": str(cert),
                },
                service,
            )
        finally:
            server.shutdown()
            thread.join(timeout=3)
