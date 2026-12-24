"""Index current manuals; inactive versions need no postings. Pause all writers."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.mysql import BINARY

revision = "008_manual_index"
down_revision = "007_queue_counts"
branch_labels = None
depends_on = None


def upgrade():
    from helpdesk.manual_index import rebuild

    db = op.get_bind()
    if not sa.inspect(db).has_table("manual_postings"):
        op.create_table(
            "manual_postings",
            sa.Column(
                "term",
                sa.LargeBinary(32).with_variant(BINARY(32), "mysql"),
                primary_key=True,
            ),
            sa.Column("doc_id", sa.String(64), primary_key=True),
            sa.Column("version", sa.Integer, primary_key=True),
            sa.Column("windows", sa.BigInteger, nullable=False),
            sa.ForeignKeyConstraint(
                ["doc_id", "version"],
                ["documents.id", "documents.version"],
                name="fk_postings_document",
            ),
        )
    if "ix_postings_version" not in {
        i["name"] for i in sa.inspect(db).get_indexes("manual_postings")
    }:
        op.create_index("ix_postings_version", "manual_postings", ["doc_id", "version"])
    rebuild(db)


def downgrade():
    op.drop_table("manual_postings")
