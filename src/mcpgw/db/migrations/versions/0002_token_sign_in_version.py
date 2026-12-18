"""The sign-in version a stored token belongs to (build log 19).

A token row written for another version of the sign-in counts as empty, so a
token fetched with an old secret is never used for new settings. A release
only adds to the schema (ADR section 17), so this is a new migration rather
than a change to 0001: databases that are already at 0001 get the column too.

Revision ID: 0002
Revises: 0001
"""

from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add the column. Existing rows have no version, so they count as empty once.

    ``IF NOT EXISTS``: databases made by a pre-release build already have it.
    """
    op.execute("ALTER TABLE sign_in_token ADD COLUMN IF NOT EXISTS sign_in_version VARCHAR(64)")


def downgrade() -> None:
    """Remove the column."""
    op.drop_column("sign_in_token", "sign_in_version")
