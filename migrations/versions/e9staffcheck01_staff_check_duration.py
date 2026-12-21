"""Staff check: timed preset snapshot on payment requests.

- duration_minutes: the matched preset's duration frozen at issue
  (NULL = untimed payment).
- grace_minutes_snapshot: 10 for a timed parking plate, else 0,
  frozen at issue.
- valid_until: paid time + duration, set only for an approved
  payment; declined and unpaid rows keep it NULL.

Revision ID: e9staffcheck01
Revises: d4e5f6a7b8c9
"""

from alembic import op
import sqlalchemy as sa

revision = "e9staffcheck01"
down_revision = "d4e5f6a7b8c9"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "payment_requests",
        sa.Column("duration_minutes", sa.Integer(), nullable=True),
    )
    op.add_column(
        "payment_requests",
        sa.Column(
            "grace_minutes_snapshot", sa.Integer(),
            nullable=False, server_default="0",
        ),
    )
    op.add_column(
        "payment_requests",
        sa.Column("valid_until", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_check_constraint(
        "payment_requests_duration_ck", "payment_requests",
        "duration_minutes IS NULL OR duration_minutes BETWEEN 1 AND 43200",
    )
    op.create_check_constraint(
        "payment_requests_grace_ck", "payment_requests",
        "grace_minutes_snapshot BETWEEN 0 AND 43200",
    )
    op.create_check_constraint(
        "payment_requests_valid_until_ck", "payment_requests",
        "valid_until IS NULL OR (duration_minutes IS NOT NULL "
        "AND status = 'paid' AND valid_until > issued_at)",
    )


def downgrade() -> None:
    op.drop_constraint(
        "payment_requests_valid_until_ck", "payment_requests", type_="check"
    )
    op.drop_constraint(
        "payment_requests_grace_ck", "payment_requests", type_="check"
    )
    op.drop_constraint(
        "payment_requests_duration_ck", "payment_requests", type_="check"
    )
    op.drop_column("payment_requests", "valid_until")
    op.drop_column("payment_requests", "grace_minutes_snapshot")
    op.drop_column("payment_requests", "duration_minutes")
