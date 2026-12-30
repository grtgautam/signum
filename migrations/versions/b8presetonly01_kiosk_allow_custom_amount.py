"""Preset-only kiosks: allow or block typed custom amounts.

Revision ID: b8presetonly01
Revises: a7trusteddev01
"""

from alembic import op
import sqlalchemy as sa

revision = "b8presetonly01"
down_revision = "a7trusteddev01"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "kiosks",
        sa.Column(
            "allow_custom_amount",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("true"),
        ),
    )


def downgrade() -> None:
    op.drop_column("kiosks", "allow_custom_amount")
