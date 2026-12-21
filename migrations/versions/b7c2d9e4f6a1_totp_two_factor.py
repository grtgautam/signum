"""TOTP two-factor authentication and session versioning (FR-28, SEC-16).

Expand-only: nullable/defaulted columns on users, so old code keeps
running, plus the recovery_codes table (the fourteenth). Existing
accounts are not enrolled; session_version starts at 1, which also
retires every cookie issued before this migration.

Revision ID: b7c2d9e4f6a1
Revises: ea1ba202d1e8
Create Date: 2026-12-19
"""

from alembic import op
import sqlalchemy as sa

revision = "b7c2d9e4f6a1"
down_revision = "ea1ba202d1e8"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("users", sa.Column("totp_secret_enc", sa.LargeBinary(), nullable=True))
    op.add_column(
        "users", sa.Column("totp_pending_secret_enc", sa.LargeBinary(), nullable=True)
    )
    op.add_column(
        "users",
        sa.Column("totp_pending_expires_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "users", sa.Column("totp_enabled_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column("users", sa.Column("totp_last_step", sa.BigInteger(), nullable=True))
    op.add_column(
        "users",
        sa.Column(
            "totp_failed_attempts", sa.Integer(), server_default="0", nullable=False
        ),
    )
    op.add_column(
        "users", sa.Column("totp_locked_until", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column(
        "users",
        sa.Column("session_version", sa.Integer(), server_default="1", nullable=False),
    )
    op.create_table(
        "recovery_codes",
        sa.Column("id", sa.String(length=16), nullable=False),
        sa.Column("user_id", sa.String(length=16), nullable=False),
        sa.Column("code_hash", sa.LargeBinary(), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True),
            server_default=sa.func.now(), nullable=False,
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("recovery_codes_user_idx", "recovery_codes", ["user_id"])
    op.create_index(
        "recovery_codes_hash_uq", "recovery_codes", ["code_hash"], unique=True
    )


def downgrade() -> None:
    # Loses every enrolment and recovery code; accounts fall back to
    # password-only sign-in and old cookies stop matching a version.
    op.drop_index("recovery_codes_hash_uq", table_name="recovery_codes")
    op.drop_index("recovery_codes_user_idx", table_name="recovery_codes")
    op.drop_table("recovery_codes")
    op.drop_column("users", "session_version")
    op.drop_column("users", "totp_locked_until")
    op.drop_column("users", "totp_failed_attempts")
    op.drop_column("users", "totp_last_step")
    op.drop_column("users", "totp_enabled_at")
    op.drop_column("users", "totp_pending_expires_at")
    op.drop_column("users", "totp_pending_secret_enc")
    op.drop_column("users", "totp_secret_enc")
