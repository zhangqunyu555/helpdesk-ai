"""Recover a user's drafts in modification order. Preserve unknown legacy times."""

import sqlalchemy as sa
from alembic import op

revision = "003_draft_history"
down_revision = "002_jobs_indexes"
branch_labels = None
depends_on = None


def upgrade():
    db = sa.inspect(op.get_bind())
    if not any(c["name"] == "updated_at" for c in db.get_columns("drafts")):
        op.add_column(
            "drafts",
            sa.Column("updated_at", sa.String(40), nullable=False, server_default=""),
        )
    if not any(
        i["name"] == "ix_drafts_owner_updated" for i in db.get_indexes("drafts")
    ):
        op.create_index(
            "ix_drafts_owner_updated",
            "drafts",
            ["team_id", "owner_id", "updated_at", "id"],
        )


def downgrade():
    op.drop_index("ix_drafts_owner_updated", table_name="drafts")
    op.drop_column("drafts", "updated_at")
