"""Drop the active kiosk limit from organisations.

Revision ID: e2b5c8d1f4a9
Revises: d7f2a9c4b1e8
Create Date: 2026-12-15
"""

from alembic import op
import sqlalchemy as sa

revision = "e2b5c8d1f4a9"
down_revision = "d7f2a9c4b1e8"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_constraint("organisations_tier_ck", "organisations", type_="check")
    op.drop_column("organisations", "tier_limit")


def downgrade() -> None:
    op.add_column(
        "organisations",
        sa.Column("tier_limit", sa.Integer(), server_default="10", nullable=False),
    )
    op.create_check_constraint("organisations_tier_ck", "organisations", "tier_limit > 0")
