"""Trusted staff-check devices.

One row per shared tablet allowed to open the standalone staff check
page without typing a TOTP code every time. Only the SHA-256 hash of
the 256-bit device token is stored; the raw token is in the cookie.

Revision ID: a7trusteddev01
Revises: f2bgv4lib01
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "a7trusteddev01"
down_revision = "f2bgv4lib01"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "trusted_devices",
        sa.Column("id", sa.String(length=16), nullable=False),
        sa.Column("organisation_id", sa.String(length=16), nullable=False),
        sa.Column("created_by", sa.String(length=16), nullable=False),
        sa.Column("label", sa.String(length=80), nullable=False),
        sa.Column("token_hash", sa.LargeBinary(), nullable=False),
        sa.Column(
            "location_ids", postgresql.JSONB(),
            server_default=sa.text("'[]'::jsonb"), nullable=False,
        ),
        sa.Column(
            "created_at", sa.DateTime(timezone=True),
            server_default=sa.text("now()"), nullable=False,
        ),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["organisation_id"], ["organisations.id"]),
        sa.ForeignKeyConstraint(["created_by"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "trusted_devices_token_uq", "trusted_devices", ["token_hash"], unique=True
    )
    op.create_index(
        "trusted_devices_org_idx", "trusted_devices", ["organisation_id"], unique=False
    )


def downgrade() -> None:
    op.drop_index("trusted_devices_org_idx", table_name="trusted_devices")
    op.drop_index("trusted_devices_token_uq", table_name="trusted_devices")
    op.drop_table("trusted_devices")
