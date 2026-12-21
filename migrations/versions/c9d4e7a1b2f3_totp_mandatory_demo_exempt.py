"""Mandatory TOTP: seeded-demo exemption flag (FR-28, SEC-16).

TOTP is now mandatory for every real organisation account at every
sign-in, with exactly two labelled exemptions: the operator (password
only, no column needed) and a seeded demo account. This column marks
the demo exemption. It defaults to false for every existing row --
the migration exempts nobody -- and only scripts/seed.py and the
landing-page demo service set it, at creation time, on accounts they
create. Registration and invitation acceptance never set it, so the
exemption cannot be claimed by registering a demo-looking email
address. An already-seeded demo database must be reseeded
(scripts/seed.py --force on a demo database) for its demo accounts
to carry the exemption.

Revision ID: c9d4e7a1b2f3
Revises: b7c2d9e4f6a1
Create Date: 2026-12-19
"""

from alembic import op
import sqlalchemy as sa

revision = "c9d4e7a1b2f3"
down_revision = "b7c2d9e4f6a1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column(
            "totp_demo_exempt", sa.Boolean(),
            server_default=sa.text("false"), nullable=False,
        ),
    )


def downgrade() -> None:
    # Demo accounts lose the exemption and are forced through TOTP
    # setup at their next sign-in like any other account.
    op.drop_column("users", "totp_demo_exempt")
