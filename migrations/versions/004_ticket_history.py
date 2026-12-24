"""Keep versioned ticket events in the same transaction as each state transition.

Old records retain unknown ownership. Do not fabricate a historical actor.
"""

import sqlalchemy as sa
from alembic import op

revision = "004_ticket_history"
down_revision = "003_draft_history"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    if "assignee_id" not in {
        c["name"] for c in sa.inspect(bind).get_columns("tickets")
    }:
        with op.batch_alter_table("tickets") as batch:
            batch.add_column(sa.Column("assignee_id", sa.String(32)))
            batch.create_foreign_key(
                "fk_ticket_assignee", "users", ["assignee_id"], ["id"]
            )
    if "ix_tickets_queue" not in {
        i["name"] for i in sa.inspect(bind).get_indexes("tickets")
    }:
        op.create_index(
            "ix_tickets_queue",
            "tickets",
            ["team_id", "assignee_id", "status", "created_at", "id"],
        )
    if not sa.inspect(bind).has_table("ticket_events"):
        op.create_table(
            "ticket_events",
            sa.Column(
                "ticket_id",
                sa.String(32),
                sa.ForeignKey("tickets.id"),
                primary_key=True,
            ),
            sa.Column("version", sa.Integer(), primary_key=True),
            sa.Column("kind", sa.String(20), nullable=False),
            sa.Column(
                "actor_id", sa.String(32), sa.ForeignKey("users.id"), nullable=False
            ),
            sa.Column("actor", sa.String(80), nullable=False),
            sa.Column("note", sa.Text(), nullable=False),
            sa.Column("created_at", sa.String(40), nullable=False),
            sa.Column("request_id", sa.String(32), nullable=True),
        )


def downgrade():
    op.drop_table("ticket_events")
    op.drop_index("ix_tickets_queue", table_name="tickets")
    with op.batch_alter_table("tickets") as batch:
        batch.drop_constraint("fk_ticket_assignee", type_="foreignkey")
        batch.drop_column("assignee_id")
