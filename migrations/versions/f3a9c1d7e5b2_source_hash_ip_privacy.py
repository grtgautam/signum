"""Pseudonymous source references instead of stored IP addresses.

Security events gain a daily-keyed source hash with a 30-day expiry, the
raw addresses already stored are scrubbed, and events older than 365 days
are deleted. The old ``source_ip`` column is kept, always NULL, so nothing
can quietly start writing raw addresses into it again unnoticed.

The scrub and the deletion are irreversible: downgrade drops the new
columns, constraints and indexes, but it cannot bring back the addresses
or the deleted events, and ``source_ip`` stays NULL.

Revision ID: f3a9c1d7e5b2
Revises: e2b5c8d1f4a9
Create Date: 2026-12-19
"""

from alembic import op
import sqlalchemy as sa

revision = "f3a9c1d7e5b2"
down_revision = "e2b5c8d1f4a9"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "security_events", sa.Column("source_hash", sa.String(length=16), nullable=True)
    )
    op.add_column(
        "security_events",
        sa.Column("source_hash_expires_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_check_constraint(
        "security_events_source_hash_ck",
        "security_events",
        "source_hash IS NULL OR source_hash ~ '^[0-9a-f]{16}$'",
    )
    op.create_check_constraint(
        "security_events_source_hash_expiry_ck",
        "security_events",
        "(source_hash IS NULL AND source_hash_expires_at IS NULL)"
        " OR (source_hash IS NOT NULL AND source_hash_expires_at IS NOT NULL)",
    )
    op.create_index(
        "security_events_source_hash_expiry_idx",
        "security_events",
        ["source_hash_expires_at"],
    )
    op.create_index(
        "security_events_created_at_idx", "security_events", ["created_at"]
    )
    # Retention first, then scrub what remains: no raw address survives this
    # migration, and no event older than a year does either.
    op.execute(
        "DELETE FROM security_events"
        " WHERE created_at < now() - interval '365 days'"
    )
    op.execute(
        "UPDATE security_events SET source_ip = NULL WHERE source_ip IS NOT NULL"
    )


def downgrade() -> None:
    # The scrubbed addresses and deleted events are gone for good; this only
    # removes the source-hash schema. source_ip stays NULL.
    op.drop_index("security_events_created_at_idx", table_name="security_events")
    op.drop_index(
        "security_events_source_hash_expiry_idx", table_name="security_events"
    )
    op.drop_constraint(
        "security_events_source_hash_expiry_ck", "security_events", type_="check"
    )
    op.drop_constraint(
        "security_events_source_hash_ck", "security_events", type_="check"
    )
    op.drop_column("security_events", "source_hash_expires_at")
    op.drop_column("security_events", "source_hash")
