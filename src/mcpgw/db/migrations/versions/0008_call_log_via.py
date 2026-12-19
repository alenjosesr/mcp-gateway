"""Where a call came from: ``call_log.via``.

``try_it`` marks a call an admin ran from the console's Try it page; the
``person`` column then names that admin (as ``MCPGW_LOG_PEOPLE`` says). An
app's own calls leave it empty. Adding a nullable column to the partitioned
table adds it to every partition, and older copies simply don't write it.

``ix_call_log_try_it`` is a partial index over just those rows, so the context
budget can subtract Try it runs from the per-minute counts without reading
the app's whole call log. An index on the partitioned table is created on
every partition, and on each new one.

Revision ID: 0008
Revises: 0007
"""

import sqlalchemy as sa
from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add ``via`` and the partial index over Try it runs."""
    op.add_column("call_log", sa.Column("via", sa.String(length=20), nullable=True))
    op.create_index(
        "ix_call_log_try_it",
        "call_log",
        ["app", "ts"],
        postgresql_where=sa.text("via = 'try_it'"),
    )


def downgrade() -> None:
    """Drop the index and ``via``."""
    op.drop_index("ix_call_log_try_it", table_name="call_log")
    op.drop_column("call_log", "via")
