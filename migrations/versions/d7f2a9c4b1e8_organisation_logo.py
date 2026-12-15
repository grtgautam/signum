"""The company logo shown on the kiosk header.

Revision ID: d7f2a9c4b1e8
Revises: c4e8b1a7d250
Create Date: 2026-12-15
"""

from alembic import op
import sqlalchemy as sa

revision = "d7f2a9c4b1e8"
down_revision = "c4e8b1a7d250"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("organisations", sa.Column("logo_image", sa.LargeBinary(), nullable=True))
    op.add_column("organisations", sa.Column("logo_mime", sa.String(length=32), nullable=True))
    op.add_column(
        "organisations",
        sa.Column("logo_updated_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("organisations", "logo_updated_at")
    op.drop_column("organisations", "logo_mime")
    op.drop_column("organisations", "logo_image")
