"""Where a call came from: ``call_log.via``.

``try_it`` marks a call an admin ran from the console's Try it page; the
``person`` column then names that admin (as ``MCPGW_LOG_PEOPLE`` says). An
app's own calls leave it empty. Adding a nullable column to the partitioned
table adds it to every partition, and older copies simply don't write it.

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
    """Add ``via``."""
    op.add_column("call_log", sa.Column("via", sa.String(length=20), nullable=True))


def downgrade() -> None:
    """Drop ``via``."""
    op.drop_column("call_log", "via")
