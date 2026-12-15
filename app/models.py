"""SQLAlchemy models. One shared schema, organisation_id on every owned row."""

from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import INET, JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


def _ts() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class Organisation(Base):
    __tablename__ = "organisations"
    __table_args__ = (
        CheckConstraint("length(name) BETWEEN 2 AND 120", name="organisations_name_ck"),
        CheckConstraint(
            "status IN ('active', 'suspended', 'closed')", name="organisations_status_ck"
        ),
    )

    id: Mapped[str] = mapped_column(String(16), primary_key=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="active")
    signing_key_id: Mapped[str | None] = mapped_column(
        String(16), ForeignKey("signing_keys.key_id", name="organisations_signing_key_fk"), nullable=True
    )
    # The company logo shown on the kiosk header. Bytes in the row, like the
    # kiosk screen picture, so a restart does not lose it.
    logo_image: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    logo_mime: Mapped[str | None] = mapped_column(String(32), nullable=True)
    logo_updated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = _ts()


class SigningKey(Base):
    __tablename__ = "signing_keys"

    key_id: Mapped[str] = mapped_column(String(16), primary_key=True)
    organisation_id: Mapped[str] = mapped_column(
        String(16), ForeignKey("organisations.id"), nullable=False, index=True
    )
    public_key: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    private_key_enc: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    created_at: Mapped[datetime] = _ts()
    retired_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class User(Base):
    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String(16), primary_key=True)
    email: Mapped[str] = mapped_column(String(254), nullable=False)
    password_hash: Mapped[str] = mapped_column(Text, nullable=False)
    failed_attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    is_operator: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    created_at: Mapped[datetime] = _ts()

    __table_args__ = (Index("users_email_uq", text("lower(email)"), unique=True),)


class Location(Base):
    __tablename__ = "locations"
    __table_args__ = (
        CheckConstraint("status IN ('active', 'inactive')", name="locations_status_ck"),
        Index("locations_org_idx", "organisation_id"),
    )

    id: Mapped[str] = mapped_column(String(16), primary_key=True)
    organisation_id: Mapped[str] = mapped_column(String(16), ForeignKey("organisations.id"), nullable=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    address: Mapped[str | None] = mapped_column(String(200), nullable=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="active")
    created_at: Mapped[datetime] = _ts()


class Kiosk(Base):
    __tablename__ = "kiosks"
    __table_args__ = (
        CheckConstraint("status IN ('active', 'disabled', 'revoked')", name="kiosks_status_ck"),
        CheckConstraint("amount_mode IN ('fixed', 'customer')", name="kiosks_amount_mode_ck"),
        CheckConstraint(
            "fixed_amount_minor IS NULL OR fixed_amount_minor > 0", name="kiosks_fixed_amount_ck"
        ),
        CheckConstraint(
            "max_amount_minor IS NULL OR max_amount_minor > 0", name="kiosks_max_amount_ck"
        ),
        CheckConstraint(
            "background_scene IS NULL OR background_scene IN ('cafe', 'parking', 'store')",
            name="kiosks_background_scene_ck",
        ),
        UniqueConstraint("location_id", "name", name="kiosks_loc_name_uq"),
        Index("kiosks_org_idx", "organisation_id"),
    )

    id: Mapped[str] = mapped_column(String(16), primary_key=True)
    location_id: Mapped[str] = mapped_column(String(16), ForeignKey("locations.id"), nullable=False)
    organisation_id: Mapped[str] = mapped_column(String(16), ForeignKey("organisations.id"), nullable=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    secret_hash: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="active")
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = _ts()

    # What the customer pays (FR-25). "customer" keeps the free amount entry.
    amount_mode: Mapped[str] = mapped_column(
        String(16), nullable=False, server_default="customer"
    )
    fixed_amount_minor: Mapped[int | None] = mapped_column(Integer, nullable=True)
    fixed_label: Mapped[str | None] = mapped_column(String(80), nullable=True)
    max_amount_minor: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # A list of {"label": str, "amount_minor": int}, at most six. JSONB keeps the
    # schema at thirteen tables; the list is always replaced, never edited in place.
    amount_presets: Mapped[list] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )

    # The screen background (FR-25). Bytes in the row, because a free host has no
    # permanent disk. Downscaled and re-encoded before it is stored.
    background_image: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    background_mime: Mapped[str | None] = mapped_column(String(32), nullable=True)
    background_updated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # A built-in scene from the shipped set, used when no picture was uploaded.
    # NULL means the plain default scene.
    background_scene: Mapped[str | None] = mapped_column(String(16), nullable=True)


class Membership(Base):
    __tablename__ = "memberships"
    __table_args__ = (
        CheckConstraint("role IN ('owner', 'manager', 'viewer')", name="memberships_role_ck"),
        UniqueConstraint("organisation_id", "user_id", name="memberships_org_user_uq"),
    )

    id: Mapped[str] = mapped_column(String(16), primary_key=True)
    organisation_id: Mapped[str] = mapped_column(String(16), ForeignKey("organisations.id"), nullable=False)
    user_id: Mapped[str] = mapped_column(String(16), ForeignKey("users.id"), nullable=False, index=True)
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    created_at: Mapped[datetime] = _ts()
    deactivated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class MembershipLocation(Base):
    __tablename__ = "membership_locations"

    membership_id: Mapped[str] = mapped_column(
        String(16), ForeignKey("memberships.id", ondelete="CASCADE"), primary_key=True
    )
    location_id: Mapped[str] = mapped_column(
        String(16), ForeignKey("locations.id"), primary_key=True
    )


class InvitationLocation(Base):
    """Locations attached to a pending invitation.

    The brief stores the invited scope nowhere, so this small table holds it
    until the invitation is accepted; docs/decisions.md records the addition.
    """

    __tablename__ = "invitation_locations"

    invitation_id: Mapped[str] = mapped_column(
        String(16), ForeignKey("invitations.id", ondelete="CASCADE"), primary_key=True
    )
    location_id: Mapped[str] = mapped_column(String(16), ForeignKey("locations.id"), primary_key=True)


class Invitation(Base):
    __tablename__ = "invitations"
    __table_args__ = (
        CheckConstraint("role IN ('owner', 'manager', 'viewer')", name="invitations_role_ck"),
        Index("invitations_token_uq", "token_hash", unique=True),
    )

    id: Mapped[str] = mapped_column(String(16), primary_key=True)
    organisation_id: Mapped[str] = mapped_column(String(16), ForeignKey("organisations.id"), nullable=False)
    email: Mapped[str] = mapped_column(String(254), nullable=False)
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    token_hash: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    invited_by: Mapped[str] = mapped_column(String(16), ForeignKey("users.id"), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = _ts()


class PaymentRequest(Base):
    __tablename__ = "payment_requests"
    __table_args__ = (
        CheckConstraint("amount_minor > 0", name="payment_requests_amount_ck"),
        CheckConstraint("currency ~ '^[A-Z]{3}$'", name="payment_requests_currency_ck"),
        CheckConstraint(
            "status IN ('issued','scanned','paying','paid','declined','expired')",
            name="payment_requests_status_ck",
        ),
        CheckConstraint("expires_at > issued_at", name="payment_requests_expiry_ck"),
        Index("payment_requests_nonce_uq", "nonce", unique=True),
        UniqueConstraint("organisation_id", "ref", name="payment_requests_ref_uq"),
        Index("payment_requests_kiosk_time_idx", "kiosk_id", text("issued_at DESC")),
        Index("payment_requests_org_idx", "organisation_id"),
    )

    id: Mapped[str] = mapped_column(String(16), primary_key=True)
    organisation_id: Mapped[str] = mapped_column(String(16), ForeignKey("organisations.id"), nullable=False)
    kiosk_id: Mapped[str] = mapped_column(String(16), ForeignKey("kiosks.id"), nullable=False)
    ref: Mapped[str] = mapped_column(String(16), nullable=False)
    description: Mapped[str | None] = mapped_column(String(80), nullable=True)
    amount_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    nonce: Mapped[str] = mapped_column(String(32), nullable=False)
    signature: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    key_id: Mapped[str] = mapped_column(String(16), ForeignKey("signing_keys.key_id"), nullable=False)
    issued_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="issued")
    scanned_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    session_token_hash: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    session_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = _ts()


class Transaction(Base):
    __tablename__ = "transactions"
    __table_args__ = (
        CheckConstraint("status IN ('approved','declined')", name="transactions_status_ck"),
        Index("transactions_request_uq", "payment_request_id", unique=True),
        Index("transactions_org_time_idx", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(16), primary_key=True)
    payment_request_id: Mapped[str] = mapped_column(
        String(16), ForeignKey("payment_requests.id"), nullable=False
    )
    reference: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    amount_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    created_at: Mapped[datetime] = _ts()


class SecurityEvent(Base):
    __tablename__ = "security_events"
    __table_args__ = (Index("security_events_org_time_idx", "organisation_id", text("created_at DESC")),)

    id: Mapped[str] = mapped_column(String(16), primary_key=True)
    organisation_id: Mapped[str | None] = mapped_column(
        String(16), ForeignKey("organisations.id"), nullable=True
    )
    kiosk_id_verified: Mapped[str | None] = mapped_column(
        String(16), ForeignKey("kiosks.id"), nullable=True
    )
    # claimed, not verified: it comes from an untrusted payload, so no foreign key
    kiosk_id_claimed: Mapped[str | None] = mapped_column(String(16), nullable=True)
    type: Mapped[str] = mapped_column(String(32), nullable=False)
    source_ip: Mapped[str | None] = mapped_column(INET, nullable=True)
    created_at: Mapped[datetime] = _ts()


class AuditLog(Base):
    __tablename__ = "audit_log"
    __table_args__ = (Index("audit_log_org_time_idx", "organisation_id", text("created_at DESC")),)

    id: Mapped[str] = mapped_column(String(16), primary_key=True)
    # NULL is a platform-level row: an action of the operator, which belongs to
    # no tenant. Tenant rows always carry the organisation.
    organisation_id: Mapped[str | None] = mapped_column(
        String(16), ForeignKey("organisations.id"), nullable=True
    )
    actor_user_id: Mapped[str | None] = mapped_column(String(16), ForeignKey("users.id"), nullable=True)
    action: Mapped[str] = mapped_column(String(48), nullable=False)
    target: Mapped[str | None] = mapped_column(String(120), nullable=True)
    created_at: Mapped[datetime] = _ts()
