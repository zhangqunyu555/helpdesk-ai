"""Versioned evidence pointers and full-size utf8mb4 document bodies."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.mysql import MEDIUMTEXT

revision = "006_draft_evidence"
down_revision = "005_sessions"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    if not sa.inspect(bind).has_table("draft_evidence"):
        op.create_table(
            "draft_evidence",
            sa.Column(
                "draft_id", sa.String(32), sa.ForeignKey("drafts.id"), primary_key=True
            ),
            sa.Column("draft_version", sa.Integer, primary_key=True),
            sa.Column("position", sa.Integer, primary_key=True),
            sa.Column("source_type", sa.String(16), nullable=False),
            sa.Column("source_id", sa.String(64), nullable=False),
            sa.Column("version", sa.Integer, nullable=False),
            sa.Column("start_offset", sa.Integer, nullable=False),
            sa.Column("quote_length", sa.Integer, nullable=False),
            sa.Column("quote_digest", sa.String(64), nullable=False),
        )
    if bind.dialect.name == "mysql":
        for table in ("documents", "document_jobs"):
            op.alter_column(
                table,
                "text",
                existing_type=sa.Text(),
                type_=MEDIUMTEXT(),
                existing_nullable=False,
            )


def downgrade():
    bind = op.get_bind()
    if bind.dialect.name == "mysql":
        for table in ("documents", "document_jobs"):
            if bind.scalar(
                sa.text(f"SELECT COUNT(*) FROM {table} WHERE OCTET_LENGTH(text)>65535")
            ):
                raise RuntimeError("Cannot shrink document bodies without data loss")
        for table in ("documents", "document_jobs"):
            op.alter_column(
                table,
                "text",
                existing_type=MEDIUMTEXT(),
                type_=sa.Text(),
                existing_nullable=False,
            )
    op.drop_table("draft_evidence")
