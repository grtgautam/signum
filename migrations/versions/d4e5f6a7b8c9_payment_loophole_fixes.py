"""Payment loophole fixes: pay-claim lease, issue idempotency, cancel.

- pay_claimed_at / pay_claim_token_hash: the "paying" reclaim lease
  runs from when the claim was taken, not from scanned_at, and only
  the claim-token holder may finalise it. Existing "paying" rows are
  backfilled from scanned_at so they keep a lease instead of becoming
  instantly reclaimable.
- issue_idempotency_key_hash: one idempotency key per kiosk issues at
  most one code.
- cancelled_at: a cancelled code is told apart from an unscanned
  expired one without overloading scanned_at.

Revision ID: d4e5f6a7b8c9
Revises: c8d3e5f7a9b2
"""

from alembic import op
import sqlalchemy as sa

revision = "d4e5f6a7b8c9"
down_revision = "c8d3e5f7a9b2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "payment_requests",
        sa.Column("pay_claimed_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "payment_requests",
        sa.Column("pay_claim_token_hash", sa.LargeBinary(), nullable=True),
    )
    op.add_column(
        "payment_requests",
        sa.Column("issue_idempotency_key_hash", sa.LargeBinary(), nullable=True),
    )
    op.add_column(
        "payment_requests",
        sa.Column("cancelled_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.execute(
        "UPDATE payment_requests SET pay_claimed_at = scanned_at "
        "WHERE status = 'paying' AND pay_claimed_at IS NULL"
    )
    op.create_unique_constraint(
        "payment_requests_issue_idem_uq",
        "payment_requests",
        ["kiosk_id", "issue_idempotency_key_hash"],
    )


def downgrade() -> None:
    op.drop_constraint(
        "payment_requests_issue_idem_uq", "payment_requests", type_="unique"
    )
    op.drop_column("payment_requests", "cancelled_at")
    op.drop_column("payment_requests", "issue_idempotency_key_hash")
    op.drop_column("payment_requests", "pay_claim_token_hash")
    op.drop_column("payment_requests", "pay_claimed_at")
