"""Password rotation revokes sessions. Mark known legacy demo users conservatively."""

import sqlalchemy as sa
from alembic import op

revision = "005_sessions"
down_revision = "004_ticket_history"
branch_labels = None
depends_on = None


def upgrade():
    fields = {c["name"] for c in sa.inspect(op.get_bind()).get_columns("users")}
    if "session_version" not in fields:
        op.add_column(
            "users",
            sa.Column(
                "session_version", sa.Integer, server_default="1", nullable=False
            ),
        )
    if "is_demo" not in fields:
        op.add_column(
            "users",
            sa.Column("is_demo", sa.Boolean, server_default=sa.false(), nullable=False),
        )
        op.execute(
            "UPDATE users SET is_demo=1 WHERE username IN "
            "('alpha-user','alpha-peer','alpha-agent','alpha-backup','beta-user','beta-agent')"
        )


def downgrade():
    op.drop_column("users", "is_demo")
    op.drop_column("users", "session_version")
