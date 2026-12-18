"""Roles and the login method on UI sessions (company login for the console).

A session now says who it belongs to in two ways (``username`` for the change
log, ``display_name`` for the sidebar), how they logged in (``password`` for
the local admin, ``oidc`` for the company login), and what they may do
(``admin`` or ``viewer``). Sessions from before this change were all made by
the local admin, so they get ``admin`` and ``password``.

Revision ID: 0006
Revises: 0005
"""

import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add ``role``, ``method``, ``display_name`` and ``roles_digest``; widen ``username``."""
    op.alter_column(
        "ui_session", "username", type_=sa.String(length=200), existing_type=sa.String(100)
    )
    op.add_column(
        "ui_session",
        sa.Column("role", sa.String(length=20), server_default="admin", nullable=False),
    )
    op.add_column(
        "ui_session",
        sa.Column("method", sa.String(length=20), server_default="password", nullable=False),
    )
    op.add_column("ui_session", sa.Column("display_name", sa.String(length=200), nullable=True))
    op.add_column("ui_session", sa.Column("roles_digest", sa.String(length=64), nullable=True))


def downgrade() -> None:
    """Company sessions can't be told apart from the local admin's afterwards: end them."""
    op.execute("DELETE FROM ui_session WHERE method <> 'password'")
    for column in ("roles_digest", "display_name", "method", "role"):
        op.drop_column("ui_session", column)
    op.alter_column(
        "ui_session", "username", type_=sa.String(length=100), existing_type=sa.String(200)
    )
