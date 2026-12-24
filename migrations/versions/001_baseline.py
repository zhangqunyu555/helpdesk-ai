"""v0.1 schema baseline; safely adopt existing local databases without replacing rows."""

from alembic import op
from sqlalchemy import (
    Boolean,
    Column,
    ForeignKey,
    Integer,
    MetaData,
    String,
    Table,
    Text,
)

revision = "001_baseline"
down_revision = None
branch_labels = None
depends_on = None

metadata = MetaData()
users = Table(
    "users",
    metadata,
    Column("id", String(32), primary_key=True),
    Column("username", String(80), nullable=False, unique=True),
    Column("password_hash", String(255), nullable=False),
    Column("team_id", String(32), nullable=False),
    Column("role", String(16), nullable=False),
)
drafts = Table(
    "drafts",
    metadata,
    Column("id", String(32), primary_key=True),
    Column("owner_id", String(32), ForeignKey("users.id"), nullable=False),
    Column("team_id", String(32), nullable=False),
    Column("title", String(200), nullable=False),
    Column("description", Text, nullable=False),
    Column("version", Integer, nullable=False),
    Column("status", String(16), nullable=False),
    Column("ticket_id", String(32)),
    Column("confirmed_version", Integer),
)
tickets = Table(
    "tickets",
    metadata,
    Column("id", String(32), primary_key=True),
    Column("team_id", String(32), nullable=False, index=True),
    Column("requester_id", String(32), ForeignKey("users.id"), nullable=False),
    Column("title", String(200), nullable=False),
    Column("description", Text, nullable=False),
    Column("status", String(16), nullable=False),
    Column("version", Integer, nullable=False),
    Column("source_draft_id", String(32), ForeignKey("drafts.id"), unique=True),
    Column("created_at", String(40), nullable=False),
)
receipts = Table(
    "receipts",
    metadata,
    Column("user_id", String(32), ForeignKey("users.id"), primary_key=True),
    Column(
        "key",
        String(128).with_variant(String(128, collation="utf8mb4_bin"), "mysql"),
        primary_key=True,
    ),
    Column("fingerprint", String(64), nullable=False),
    Column("ticket_id", String(32), ForeignKey("tickets.id"), nullable=False),
)
documents = Table(
    "documents",
    metadata,
    Column("id", String(64), primary_key=True),
    Column("version", Integer, primary_key=True),
    Column("title", String(200), nullable=False),
    Column("text", Text, nullable=False),
    Column("team_id", String(32)),
    Column("is_current", Boolean, nullable=False),
)


def upgrade():
    metadata.create_all(op.get_bind())


def downgrade():
    metadata.drop_all(op.get_bind())
