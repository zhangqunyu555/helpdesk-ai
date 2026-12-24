"""Build transactionally maintained operator totals. Quiesce old writers first."""

import sqlalchemy as sa
from alembic import op

revision = "007_queue_counts"
down_revision = "006_draft_evidence"
branch_labels = None
depends_on = None


def upgrade():
    if not sa.inspect(op.get_bind()).has_table("ticket_counts"):
        op.create_table(
            "ticket_counts",
            sa.Column("team_id", sa.String(32), primary_key=True),
            sa.Column("shard", sa.String(1), primary_key=True),
            sa.Column("status", sa.String(16), primary_key=True),
            sa.Column("agent", sa.String(32), primary_key=True),
            sa.Column("total", sa.BigInteger, nullable=False),
            sa.CheckConstraint("total >= 0", name="ck_ticket_counts_nonnegative"),
        )
    op.execute("DELETE FROM ticket_counts")
    op.execute("""
        INSERT INTO ticket_counts(team_id,shard,status,agent,total)
        SELECT team_id,SUBSTR(id,-1),status,
            CASE WHEN status='in_progress' THEN COALESCE(assignee_id,'') ELSE '' END,COUNT(*)
        FROM tickets
        GROUP BY team_id,SUBSTR(id,-1),status,
            CASE WHEN status='in_progress' THEN COALESCE(assignee_id,'') ELSE '' END
    """)


def downgrade():
    op.drop_table("ticket_counts")
