"""Duration buckets in the per-minute stats, for the "slowest 5%" figure.

Until now that figure sorted every call in the raw call log on each refresh,
which reaches the 5-second statement limit once the log holds millions of
rows. Bucket counts per minute let it add up a few numbers instead.

Revision ID: 0003
Revises: 0002
"""

import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add the column. Older rows keep NULL and simply don't count towards percentiles."""
    op.add_column("call_stats", sa.Column("buckets", sa.ARRAY(sa.Integer()), nullable=True))


def downgrade() -> None:
    """Remove the column."""
    op.drop_column("call_stats", "buckets")
