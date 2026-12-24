"""Exercise the real Alembic chain and preserve a legacy v0.1 ticket."""

from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text

from helpdesk.store import SCHEMA_REVISION


def test_migrations_adopt_v1_without_losing_rows(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'legacy.db'}")
    config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    with engine.begin() as connection:
        config.attributes["connection"] = connection
        command.upgrade(config, "001_baseline")
        connection.execute(
            text(
                "INSERT INTO users (id,username,password_hash,team_id,role) VALUES ('legacy-user','legacy','unused','alpha','requester')"
            )
        )
        connection.execute(
            text(
                "INSERT INTO tickets (id,team_id,requester_id,title,description,status,version,created_at) VALUES ('legacy-ticket','alpha','legacy-user','keep me','legacy content','open',1,'2026-01-01')"
            )
        )
        # A pre-Alembic v0.1 database has the tables but no revision history.
        connection.execute(text("DROP TABLE alembic_version"))
        command.upgrade(config, "head")
        assert (
            connection.scalar(
                text("SELECT title FROM tickets WHERE id='legacy-ticket'")
            )
            == "keep me"
        )
        assert (
            connection.scalar(text("SELECT version_num FROM alembic_version"))
            == SCHEMA_REVISION
        )
        assert {"document_jobs", "outbox", "document_heads"} <= set(
            inspect(connection).get_table_names()
        )
        command.upgrade(config, "head")
        assert connection.execute(
            text(
                "SELECT team_id, status, SUM(total) FROM ticket_counts GROUP BY team_id,status"
            )
        ).all() == [("alpha", "open", 1)]
        assert "ix_tickets_team_status_created" in {
            index["name"] for index in inspect(connection).get_indexes("tickets")
        }
    engine.dispose()


def test_draft_history_adopts_old_drafts_without_inventing_timestamps(tmp_path):
    from helpdesk.store import Store

    url = f"sqlite:///{tmp_path / 'old-drafts.db'}"
    engine = create_engine(url)
    config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    with engine.begin() as connection:
        config.attributes["connection"] = connection
        command.upgrade(config, "002_jobs_indexes")
        connection.execute(
            text(
                "INSERT INTO users (id,username,password_hash,team_id,role) VALUES ('u','old','unused','alpha','requester')"
            )
        )
        connection.execute(
            text(
                "INSERT INTO drafts (id,owner_id,team_id,title,description,version,status) "
                "VALUES ('d','u','alpha','接着写','内容仍在',3,'editable')"
            )
        )
        command.upgrade(config, "head")
        assert "ix_drafts_owner_updated" in {
            x["name"] for x in inspect(connection).get_indexes("drafts")
        }
    engine.dispose()
    store = Store(url)
    try:
        [item] = store.page_drafts("u")["items"]
        assert item["id"] == "d" and not item["updated_at"] and item["version"] == 3
        assert store.get_draft("u", "d")["description"] == "内容仍在"
        store.update_draft("u", "d", "有时间了", "之前的内容", 3)
        assert store.page_drafts("u")["items"][0]["updated_at"]
    finally:
        store.engine.dispose()
