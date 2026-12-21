"""Kiosk context: what a payment is for (FR-32, FR-33).

Expand-only: two columns on kiosks (defaulted, so old code keeps running)
and a nullable snapshot on payment_requests with an organisation-scoped
search index. The signed payload is untouched.

Revision ID: ea1ba202d1e8
Revises: e2b5c8d1f4a9
Create Date: 2026-12-19
"""

from alembic import op
import sqlalchemy as sa

revision = "ea1ba202d1e8"
down_revision = "f3a9c1d7b2e6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "kiosks",
        sa.Column(
            "context_type", sa.String(length=16),
            server_default="none", nullable=False,
        ),
    )
    op.add_column(
        "kiosks", sa.Column("context_label", sa.String(length=40), nullable=True)
    )
    op.create_check_constraint(
        "kiosks_context_type_ck",
        "kiosks",
        "context_type IN ('none', 'parking_plate', 'order_number', 'table', 'custom')",
    )

    op.add_column(
        "payment_requests",
        sa.Column("context_type", sa.String(length=16), nullable=True),
    )
    op.add_column(
        "payment_requests",
        sa.Column("context_label", sa.String(length=40), nullable=True),
    )
    op.add_column(
        "payment_requests",
        sa.Column("context_value", sa.String(length=20), nullable=True),
    )
    op.create_check_constraint(
        "payment_requests_context_type_ck",
        "payment_requests",
        "context_type IS NULL OR context_type IN "
        "('parking_plate', 'order_number', 'table', 'custom')",
    )
    op.create_check_constraint(
        "payment_requests_context_ck",
        "payment_requests",
        "(context_type IS NULL AND context_label IS NULL AND context_value IS NULL) "
        "OR (context_type IS NOT NULL AND context_label IS NOT NULL "
        "AND context_value IS NOT NULL)",
    )
    # Matches the model: dashboard search is upper(context_value) exact.
    op.create_index(
        "payment_requests_org_context_idx",
        "payment_requests",
        ["organisation_id", sa.literal_column("upper(context_value)")],
    )


def downgrade() -> None:
    # Loses the configured context and every snapshot; nothing else changes.
    op.drop_index("payment_requests_org_context_idx", table_name="payment_requests")
    op.drop_constraint(
        "payment_requests_context_ck", "payment_requests", type_="check"
    )
    op.drop_constraint(
        "payment_requests_context_type_ck", "payment_requests", type_="check"
    )
    op.drop_column("payment_requests", "context_value")
    op.drop_column("payment_requests", "context_label")
    op.drop_column("payment_requests", "context_type")

    op.drop_constraint("kiosks_context_type_ck", "kiosks", type_="check")
    op.drop_column("kiosks", "context_label")
    op.drop_column("kiosks", "context_type")
