"""Alembic environment: runs migrations on the connection ``mcpgw.db.migrate`` hands it."""

from alembic import context

from mcpgw.db.models import Base

target_metadata = Base.metadata


def run_migrations_online() -> None:
    """Run with the connection passed in ``config.attributes`` (no engine of our own)."""
    connection = context.config.attributes["connection"]
    context.configure(connection=connection, target_metadata=target_metadata, compare_type=True)
    with context.begin_transaction():
        context.run_migrations()


run_migrations_online()
