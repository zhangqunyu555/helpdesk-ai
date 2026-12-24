"""LangChain + OpenAI client over real loopback HTTP. Responses are scripted, not inferred."""

import json
import secrets
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import pytest
from fastapi.testclient import TestClient

from main import create_app


@pytest.fixture
def provider(monkeypatch):
    calls = []
    profile = {"error": False}
    credential = secrets.token_urlsafe(36)

    class Stub(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            assert self.path == "/v1/chat/completions"
            assert self.headers["Authorization"] == "Bearer " + credential
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            calls.append(body)
            functions = {t["function"]["name"] for t in body["tools"]}
            if profile["error"]:
                self.send_response(503)
                result = {"error": {"message": "internal-upstream-body-must-not-leak"}}
            else:
                self.send_response(200)
                if len(calls) == 1 and "search_manuals" in functions:
                    tool = "search_manuals"
                    args = {"query": "A100 无法联网"}
                else:
                    tool = "DraftReply"
                    args = {
                        "answer": "请核对设备描述与引用。",
                        "draft": {
                            "title": "A100 无法联网",
                            "description": "一楼终端无法联网",
                        },
                        "citations": [
                            {
                                "source_type": "document",
                                "source_id": "alpha-network",
                                "version": 1,
                                "quote": "先检查网络指示灯",
                            }
                        ],
                    }
                result = {
                    "id": "chatcmpl-synthetic",
                    "object": "chat.completion",
                    "created": 1700000000,
                    "model": "contract-stub",
                    "choices": [
                        {
                            "index": 0,
                            "finish_reason": "tool_calls",
                            "message": {
                                "role": "assistant",
                                "content": None,
                                "tool_calls": [
                                    {
                                        "id": "call_" + str(len(calls)),
                                        "type": "function",
                                        "function": {
                                            "name": tool,
                                            "arguments": json.dumps(
                                                args, ensure_ascii=False
                                            ),
                                        },
                                    }
                                ],
                            },
                        }
                    ],
                    "usage": {
                        "prompt_tokens": 10,
                        "completion_tokens": 5,
                        "total_tokens": 15,
                    },
                }
            raw = json.dumps(result).encode()
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    with ThreadingHTTPServer(("127.0.0.1", 0), Stub) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        for key in (
            "OPENAI_ORG_ID",
            "OPENAI_ORGANIZATION",
            "OPENAI_PROJECT",
            "OPENAI_PROXY",
            "LANGSMITH_API_KEY",
        ):
            monkeypatch.delenv(key, raising=False)
        for key in ("NO_PROXY", "no_proxy"):
            monkeypatch.setenv(key, "127.0.0.1")
        monkeypatch.setenv("AI_MODE", "langchain")
        monkeypatch.setenv("OPENAI_MODEL", "contract-stub")
        monkeypatch.setenv("OPENAI_API_KEY", credential)
        monkeypatch.setenv(
            "OPENAI_BASE_URL", f"http://127.0.0.1:{server.server_port}/v1"
        )
        try:
            yield calls, profile
        finally:
            server.shutdown()
            thread.join(timeout=5)


@pytest.mark.parametrize(
    "strategy,expected", [("single", 2), ("fixed", 1), ("multi", 2)]
)
def test_live_client_contract_with_stub(tmp_path, provider, strategy, expected):
    calls, _ = provider
    with TestClient(create_app(f"sqlite:///{tmp_path / 'api.db'}")) as c:
        login = c.post(
            "/auth/login", json={"username": "alpha-user", "password": "DemoPass123!"}
        ).json()
        auth = {"Authorization": "Bearer " + login["access_token"]}
        response = c.post(
            "/ai/draft",
            headers=auth,
            json={
                "message": "一楼 A100 无法联网，请核对手册并起草",
                "strategy": strategy,
            },
        )
        assert response.status_code == 200, response.text
        payload = response.json()
        assert len(calls) == expected and all(
            v["model"] == "contract-stub" for v in calls
        )
        assert {x["function"]["name"] for v in calls for x in v["tools"]} <= {
            "search_manuals",
            "get_ticket",
            "DraftReply",
            "consult_diagnostician",
        }
        material = json.dumps(calls[-1]["messages"], ensure_ascii=False)
        assert "alpha-network" in material and "beta-printer" not in material
        assert payload["metrics"]["model_calls"] == expected
        assert payload["usage"]["total_tokens"] == 15 * expected
        draft = payload["draft"]
        assert c.get("/drafts/" + draft["id"] + "/evidence", headers=auth).json()[
            "items"
        ][0]["current"]
        assert not c.get("/tickets", headers=auth).json()


def test_provider_failure_is_redacted_and_manual_path_still_works(tmp_path, provider):
    calls, profile = provider
    profile["error"] = True
    with TestClient(create_app(f"sqlite:///{tmp_path / 'api.db'}")) as c:
        login = c.post(
            "/auth/login", json={"username": "alpha-user", "password": "DemoPass123!"}
        ).json()
        auth = {"Authorization": "Bearer " + login["access_token"]}
        r = c.post("/ai/draft", headers=auth, json={"message": "A100 一楼无法联网"})
        assert r.status_code == 503 and "internal-upstream" not in r.text
        assert c.get("/api/drafts", headers=auth).json()["items"] == []
        assert c.post(
            "/api/manuals/search", headers=auth, json={"query": "A100"}
        ).json()["sources"]
        assert (
            c.post(
                "/drafts",
                headers=auth,
                json={"title": "手动报修", "description": "一楼 A100 无法联网"},
            ).status_code
            == 201
        )
        assert len(calls) == 1


def test_operator_can_pin_guarded_generation_before_any_provider_call(
    tmp_path, provider, monkeypatch
):
    calls, _ = provider
    monkeypatch.setenv("AI_GUARDED_ONLY", "1")
    with TestClient(create_app(f"sqlite:///{tmp_path / 'pinned.db'}")) as c:
        assert c.get("/api/info").json()["strategies"] == ["guarded"]
        login = c.post(
            "/auth/login", json={"username": "alpha-user", "password": "DemoPass123!"}
        ).json()
        auth = {"Authorization": "Bearer " + login["access_token"]}
        for strategy in ("single", "multi", "fixed"):
            denied = c.post(
                "/ai/draft",
                headers=auth,
                json={"strategy": strategy, "message": "一楼 A100 无法联网。"},
            )
            assert (
                denied.status_code == 422
                and denied.json()["detail"] == "GUARDED_REQUIRED"
            )
        response = c.post("/ai/draft", headers=auth, json={"message": "取消这次操作。"})
        assert response.is_success and response.json()["strategy"] == "guarded"
        assert not calls
