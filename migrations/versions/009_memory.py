"""Opt-in device profile and incomplete incident, with expiry and write barriers."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.mysql import MEDIUMTEXT

revision = "009_memory"
down_revision = "008_manual_index"
branch_labels = None
depends_on = None


def upgrade():
    db = op.get_bind()
    if not sa.inspect(db).has_table("memory_slots"):
        op.create_table(
            "memory_slots",
            sa.Column(
                "owner_id", sa.String(32), sa.ForeignKey("users.id"), primary_key=True
            ),
            sa.Column("team_id", sa.String(32), primary_key=True),
            sa.Column("kind", sa.String(12), primary_key=True),
            sa.Column("revision", sa.String(32), nullable=False),
            sa.Column("payload", sa.Text().with_variant(MEDIUMTEXT(), "mysql")),
            sa.Column("expires_at", sa.Double()),
        )
    if "ix_memory_expiry" not in {
        i["name"] for i in sa.inspect(db).get_indexes("memory_slots")
    }:
        op.create_index("ix_memory_expiry", "memory_slots", ["expires_at"])


def downgrade():
    # Downgrading destroys the opt-in memories.
    op.drop_table("memory_slots")
