"""Add the pricing plan label to organisations and an ops index.

Revision ID: f3a9c1d7b2e6
Revises: e2b5c8d1f4a9
Create Date: 2026-12-19

The plan is a proposal label only (free/pro/business): no billing is
connected and no limit is enforced from it. The index supports the
operator console aggregates, which group payment requests by
organisation over an issued_at window.
"""

from alembic import op
import sqlalchemy as sa

revision = "f3a9c1d7b2e6"
down_revision = "f3a9c1d7e5b2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "organisations",
        sa.Column("plan", sa.String(length=16), server_default="free", nullable=False),
    )
    op.create_check_constraint(
        "organisations_plan_ck", "organisations", "plan IN ('free', 'pro', 'business')"
    )
    op.create_index(
        "payment_requests_org_issued_idx",
        "payment_requests",
        ["organisation_id", sa.literal_column("issued_at DESC")],
    )


def downgrade() -> None:
    op.drop_index("payment_requests_org_issued_idx", table_name="payment_requests")
    op.drop_constraint("organisations_plan_ck", "organisations", type_="check")
    op.drop_column("organisations", "plan")
