"""DATABASE_URL selects the migration target; tests can provide a connection."""

import os

from alembic import context
from sqlalchemy import create_engine

from helpdesk.store import metadata

config = context.config
url = os.environ.get("DATABASE_URL") or config.get_main_option("sqlalchemy.url")


def configure(connection):
    context.configure(
        connection=connection, target_metadata=metadata, compare_type=True
    )
    with context.begin_transaction():
        context.run_migrations()


if context.is_offline_mode():
    context.configure(url=url, target_metadata=metadata, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()
else:
    connection = config.attributes.get("connection")
    if connection is not None:
        configure(connection)
    else:
        engine = create_engine(url)
        with engine.connect() as connection:
            configure(connection)
        engine.dispose()
