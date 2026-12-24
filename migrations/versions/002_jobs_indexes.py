"""Durable document import jobs and ticket seek-pagination indexes."""

from alembic import op
from sqlalchemy import (
    Column,
    Float,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    inspect,
)

revision = "002_jobs_indexes"
down_revision = "001_baseline"
branch_labels = None
depends_on = None
metadata = MetaData()
users = Table("users", metadata, Column("id", String(32), primary_key=True))
document_heads = Table(
    "document_heads",
    metadata,
    Column("id", String(64), primary_key=True),
    Column("team_id", String(32), nullable=False),
    Column("latest_submitted", Integer, nullable=False),
)
jobs = Table(
    "document_jobs",
    metadata,
    Column("id", String(32), primary_key=True),
    Column("team_id", String(32), nullable=False),
    Column("submitted_by", String(32), ForeignKey("users.id"), nullable=False),
    Column("doc_id", String(64), ForeignKey("document_heads.id"), nullable=False),
    Column("doc_version", Integer, nullable=False),
    Column("title", String(200), nullable=False),
    Column("text", Text, nullable=False),
    Column("status", String(20), nullable=False),
    Column("attempts", Integer, nullable=False, default=0),
    Column("error_code", String(64)),
    Column("created_at", String(40), nullable=False),
    Column("updated_at", String(40), nullable=False),
)
Index("ix_jobs_team_created", jobs.c.team_id, jobs.c.created_at, jobs.c.id)
outbox = Table(
    "outbox",
    metadata,
    Column("id", String(32), ForeignKey("document_jobs.id"), primary_key=True),
    Column("generation", Integer, nullable=False),
    Column("published_at", String(40)),
    Column("available_at", Float, nullable=False),
)
Index("ix_outbox_pending", outbox.c.published_at, outbox.c.available_at)

INDEXES = {
    "ix_tickets_team_created": ["team_id", "created_at", "id"],
    "ix_tickets_owner_created": ["team_id", "requester_id", "created_at", "id"],
    "ix_tickets_team_status_created": ["team_id", "status", "created_at", "id"],
    "ix_tickets_owner_status_created": [
        "team_id",
        "requester_id",
        "status",
        "created_at",
        "id",
    ],
}


def upgrade():
    connection = op.get_bind()
    for table in (document_heads, jobs, outbox):
        table.create(connection, checkfirst=True)
    existing = {item["name"] for item in inspect(connection).get_indexes("tickets")}
    for name, columns in INDEXES.items():
        if name not in existing:
            op.create_index(name, "tickets", columns)


def downgrade():
    connection = op.get_bind()
    for table in (outbox, jobs, document_heads):
        table.drop(connection, checkfirst=True)
    existing = {item["name"] for item in inspect(connection).get_indexes("tickets")}
    for name in INDEXES:
        if name in existing:
            op.drop_index(name, table_name="tickets")
