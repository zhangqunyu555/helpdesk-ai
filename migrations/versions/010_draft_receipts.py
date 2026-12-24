"""One receipt per committed AI draft operation. Store no prompt or model output."""

import sqlalchemy as sa
from alembic import op

revision = "010_draft_receipts"
down_revision = "009_memory"
branch_labels = None
depends_on = None


def upgrade():
    if not sa.inspect(op.get_bind()).has_table("draft_receipts"):
        op.create_table(
            "draft_receipts",
            sa.Column(
                "user_id", sa.String(32), sa.ForeignKey("users.id"), primary_key=True
            ),
            sa.Column("team_id", sa.String(32), primary_key=True),
            sa.Column(
                "key",
                sa.String(128).with_variant(
                    sa.String(128, collation="utf8mb4_bin"), "mysql"
                ),
                primary_key=True,
            ),
            sa.Column("fingerprint", sa.String(64), nullable=False),
            sa.Column(
                "draft_id", sa.String(32), sa.ForeignKey("drafts.id"), nullable=False
            ),
            sa.Column("saved_version", sa.Integer(), nullable=False),
        )


def downgrade():
    # After dropping receipts, old clients must not replay previously issued keys.
    op.drop_table("draft_receipts")
