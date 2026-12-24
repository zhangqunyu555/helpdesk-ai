"""Relational contract shared by transactions, projections and Alembic."""

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Column,
    Double,
    Float,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    LargeBinary,
    MetaData,
    String,
    Table,
    Text,
    false,
)
from sqlalchemy.dialects.mysql import BINARY, MEDIUMTEXT

metadata = MetaData()
users = Table(
    "users",
    metadata,
    Column("id", String(32), primary_key=True),
    Column("username", String(80), nullable=False, unique=True),
    Column("password_hash", String(255), nullable=False),
    Column("team_id", String(32), nullable=False),
    Column("role", String(16), nullable=False),
    Column("session_version", Integer, server_default="1", nullable=False),
    Column("is_demo", Boolean, server_default=false(), nullable=False),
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
    Column("updated_at", String(40), nullable=False, server_default=""),
)
Index(
    "ix_drafts_owner_updated",
    drafts.c.team_id,
    drafts.c.owner_id,
    drafts.c.updated_at,
    drafts.c.id,
)
tickets = Table(
    "tickets",
    metadata,
    Column("id", String(32), primary_key=True),
    Column("team_id", String(32), nullable=False, index=True),
    Column("requester_id", String(32), ForeignKey("users.id"), nullable=False),
    Column(
        "assignee_id", String(32), ForeignKey("users.id", name="fk_ticket_assignee")
    ),
    Column("title", String(200), nullable=False),
    Column("description", Text, nullable=False),
    Column("status", String(16), nullable=False),
    Column("version", Integer, nullable=False),
    Column("source_draft_id", String(32), ForeignKey("drafts.id"), unique=True),
    Column("created_at", String(40), nullable=False),
)
Index(
    "ix_tickets_queue",
    tickets.c.team_id,
    tickets.c.assignee_id,
    tickets.c.status,
    tickets.c.created_at,
    tickets.c.id,
)
ticket_events = Table(
    "ticket_events",
    metadata,
    Column("ticket_id", String(32), ForeignKey("tickets.id"), primary_key=True),
    Column("version", Integer, primary_key=True),
    Column("kind", String(20), nullable=False),
    Column("actor_id", String(32), ForeignKey("users.id"), nullable=False),
    Column("actor", String(80), nullable=False),
    Column("note", Text, nullable=False),
    Column("created_at", String(40), nullable=False),
    Column("request_id", String(32)),
)

draft_receipts = Table(
    "draft_receipts",
    metadata,
    Column("user_id", String(32), ForeignKey("users.id"), primary_key=True),
    Column("team_id", String(32), primary_key=True),
    Column(
        "key",
        String(128).with_variant(String(128, collation="utf8mb4_bin"), "mysql"),
        primary_key=True,
    ),
    Column("fingerprint", String(64), nullable=False),
    Column("draft_id", String(32), ForeignKey("drafts.id"), nullable=False),
    Column("saved_version", Integer, nullable=False),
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
    Column("text", Text().with_variant(MEDIUMTEXT(), "mysql"), nullable=False),
    Column("team_id", String(32)),
    Column("is_current", Boolean, nullable=False),
)


# Both pagination filters match a leftmost index prefix; id breaks timestamp ties.
Index("ix_tickets_team_created", tickets.c.team_id, tickets.c.created_at, tickets.c.id)
Index(
    "ix_tickets_owner_created",
    tickets.c.team_id,
    tickets.c.requester_id,
    tickets.c.created_at,
    tickets.c.id,
)
Index(
    "ix_tickets_team_status_created",
    tickets.c.team_id,
    tickets.c.status,
    tickets.c.created_at,
    tickets.c.id,
)
Index(
    "ix_tickets_owner_status_created",
    tickets.c.team_id,
    tickets.c.requester_id,
    tickets.c.status,
    tickets.c.created_at,
    tickets.c.id,
)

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
    Column("text", Text().with_variant(MEDIUMTEXT(), "mysql"), nullable=False),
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


draft_evidence = Table(
    "draft_evidence",
    metadata,
    Column("draft_id", String(32), ForeignKey("drafts.id"), primary_key=True),
    Column("draft_version", Integer, primary_key=True),
    Column("position", Integer, primary_key=True),
    Column("source_type", String(16), nullable=False),
    Column("source_id", String(64), nullable=False),
    Column("version", Integer, nullable=False),
    Column("start_offset", Integer, nullable=False),
    Column("quote_length", Integer, nullable=False),
    Column("quote_digest", String(64), nullable=False),
)

ticket_counts = Table(
    "ticket_counts",
    metadata,
    Column("team_id", String(32), primary_key=True),
    Column("shard", String(1), primary_key=True),
    Column("status", String(16), primary_key=True),
    Column("agent", String(32), primary_key=True),
    Column("total", BigInteger, nullable=False),
    CheckConstraint("total >= 0", name="ck_ticket_counts_nonnegative"),
)

manual_postings = Table(
    "manual_postings",
    metadata,
    Column("term", LargeBinary(32).with_variant(BINARY(32), "mysql"), primary_key=True),
    Column("doc_id", String(64), primary_key=True),
    Column("version", Integer, primary_key=True),
    Column("windows", BigInteger, nullable=False),
    ForeignKeyConstraint(
        ["doc_id", "version"],
        ["documents.id", "documents.version"],
        name="fk_postings_document",
    ),
)
Index("ix_postings_version", manual_postings.c.doc_id, manual_postings.c.version)

# Two bounded slots per owner/team. Empty rows retain only a write barrier.
memory_slots = Table(
    "memory_slots",
    metadata,
    Column("owner_id", String(32), ForeignKey("users.id"), primary_key=True),
    Column("team_id", String(32), primary_key=True),
    Column("kind", String(12), primary_key=True),
    Column("revision", String(32), nullable=False),
    Column("payload", Text().with_variant(MEDIUMTEXT(), "mysql")),
    Column("expires_at", Double()),
)
Index("ix_memory_expiry", memory_slots.c.expires_at)
