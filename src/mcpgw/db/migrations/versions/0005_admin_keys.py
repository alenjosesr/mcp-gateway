"""Admin keys, secret references and proposed tool definitions (files in Git).

Admin keys reuse ``api_key`` (``kind = "admin"``) with a source, named
permissions and extra servers. Sign-ins from a file remember their secret
references, so ``control`` can read them again every minute. A tool
definition proposed by a pipeline before a rollout says who proposed it.

Only nullable columns are added, so older copies keep working during a rolling
upgrade: they ignore the columns, and they leave ``pruned`` servers and apps
out because those aren't ``on``.

Revision ID: 0005
Revises: 0004
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add the columns."""
    op.add_column("api_key", sa.Column("source", sa.String(length=60), nullable=True))
    op.add_column(
        "api_key", sa.Column("permissions", sa.ARRAY(sa.String(length=20)), nullable=True)
    )
    op.add_column("api_key", sa.Column("servers", sa.ARRAY(sa.String(length=40)), nullable=True))
    op.add_column(
        "sign_in",
        sa.Column("secret_refs", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )
    op.add_column("tool_definition", sa.Column("proposed_by", sa.String(length=300), nullable=True))


def downgrade() -> None:
    """Remove them again."""
    op.drop_column("tool_definition", "proposed_by")
    op.drop_column("sign_in", "secret_refs")
    op.drop_column("api_key", "servers")
    op.drop_column("api_key", "permissions")
    op.drop_column("api_key", "source")
