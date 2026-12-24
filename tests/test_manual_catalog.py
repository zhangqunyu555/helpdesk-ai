"""Browse metadata, fetch a single authorized body only when explicitly opened."""

from fastapi.testclient import TestClient

from helpdesk.jobs import drain_local
from main import create_app


def test_manual_pages_hide_bodies_and_other_teams(tmp_path):
    app = create_app(f"sqlite:///{tmp_path / 'catalog.db'}")
    with TestClient(app) as c:

        def auth(name):
            reply = c.post(
                "/auth/login", json={"username": name, "password": "DemoPass123!"}
            ).json()
            return {"Authorization": "Bearer " + reply["access_token"]}, reply["user"][
                "id"
            ]

        reporter, _ = auth("alpha-user")
        staff, uid = auth("alpha-agent")
        job = app.state.store.submit_document(uid, "A100 % 手册", "一号手册的详细说明")
        drain_local(app.state.store)
        first = c.get("/api/manuals?limit=2", headers=reporter).json()
        assert len(first["items"]) == 2 and first["next_cursor"]
        second = c.get(
            "/api/manuals", params={"after": first["next_cursor"]}, headers=reporter
        ).json()
        assert len(second["items"]) == 1 and not second["next_cursor"]
        combined = first["items"] + second["items"]
        assert all("text" not in m and not m["can_edit"] for m in combined)
        assert {m["id"] for m in combined} == {
            "alpha-network",
            "public-safety",
            job["doc_id"],
        }
        assert c.get("/api/manuals/beta-printer", headers=staff).status_code == 404
        assert (
            c.get("/api/manuals/public-safety", headers=staff).json()["can_edit"]
            is False
        )
        doc = c.get("/api/manuals/" + job["doc_id"], headers=staff).json()
        assert doc["can_edit"] and doc["text"] == "一号手册的详细说明"
        result = c.get("/api/manuals", params={"q": "%"}, headers=staff).json()
        assert [item["id"] for item in result["items"]] == [doc["id"]]
        assert c.get("/api/manuals?limit=5000", headers=staff).status_code == 422
