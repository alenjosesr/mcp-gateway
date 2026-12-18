"""Client IDs of apps that sign in with company tokens.

An app may call ``/mcp`` with a token from the company login. The pair
(issuer, client ID) says which app it is, so each pair belongs to one app at
most. A row without an app is a client that was refused because no app has
its client ID yet; the Apps page offers to add it.

Revision ID: 0005
Revises: 0004
"""

import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create ``app_client``."""
    op.create_table(
        "app_client",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("issuer", sa.String(length=500), nullable=False),
        sa.Column("client_id", sa.String(length=200), nullable=False),
        sa.Column("app_id", sa.UUID(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["app_id"], ["app.id"], name=op.f("fk_app_client_app_id_app"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_app_client")),
        sa.UniqueConstraint("issuer", "client_id", name=op.f("uq_app_client_issuer")),
    )


def downgrade() -> None:
    """Drop ``app_client``."""
    op.drop_table("app_client")
