"""SQLAlchemy models. One shared schema, organisation_id on every owned row."""

import re
from datetime import datetime, timezone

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
    # Column default: database now() timestamp.
    return mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class Organisation(Base):
    __tablename__ = "organisations"
    __table_args__ = (
        CheckConstraint("length(name) BETWEEN 2 AND 120", name="organisations_name_ck"),
        CheckConstraint(
            "status IN ('active', 'suspended', 'closed')", name="organisations_status_ck"
        ),
        CheckConstraint(
            "plan IN ('free', 'pro', 'business')", name="organisations_plan_ck"
        ),
    )

    id: Mapped[str] = mapped_column(String(16), primary_key=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="active")
    # Pricing plan label (FR-31), assigned by the operator. It is a proposal
    # only: no billing is connected and no limit is enforced from this value.
    # See app/services/plans.py.
    plan: Mapped[str] = mapped_column(
        String(16), nullable=False, default="free", server_default="free"
    )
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
    is_demo: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=text("false"))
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
    is_demo: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=text("false"))
    created_at: Mapped[datetime] = _ts()

    # Mandatory TOTP two-factor authentication (FR-28, SEC-16): every
    # real organisation sign-in needs the password and a code, every
    # time. The only exceptions are a seeded demo account
    # (totp_demo_exempt below) and the operator, both labelled as
    # exempt wherever they are shown. The secret
    # is AES-256-GCM encrypted under PLATFORM_KEK (security/totp.py) and
    # is never returned by a route after enrolment. A pending secret is
    # kept apart until a code proves the app was set up, so a half-done
    # enrolment cannot lock the account. totp_last_step makes each code
    # single-use: only a strictly later step is accepted.
    totp_secret_enc: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    totp_pending_secret_enc: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    totp_pending_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    totp_enabled_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    totp_last_step: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    # Separate from the password lockout: guessing codes must not be
    # counted as guessing passwords, or the other way round.
    totp_failed_attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="0"
    )
    totp_locked_until: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # Seeded-demo exemption from mandatory TOTP. Only scripts/seed.py
    # and the landing-page demo service set this, at creation time, on
    # accounts they create; registration and invitation acceptance
    # never set it, so nobody can claim the exemption by registering a
    # demo-looking email address. It applies only while the account is
    # not enrolled: a demo account that sets TOTP up is then asked for
    # a code at every sign-in like any other account.
    totp_demo_exempt: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    # Bumped on sign-out, password change and 2FA change. A session
    # cookie carries the version it was issued with, so an old cookie
    # stops working at once instead of living until its 8-hour expiry.
    session_version: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default="1"
    )

    __table_args__ = (Index("users_email_uq", text("lower(email)"), unique=True),)

    @property
    def totp_enabled(self) -> bool:
        # True when a confirmed secret exists.
        return self.totp_enabled_at is not None and self.totp_secret_enc is not None

    @property
    def totp_exempt(self) -> bool:
        """Seeded demo account, not enrolled: the only TOTP exemption."""
        return bool(self.totp_demo_exempt) and not self.totp_enabled


class RecoveryCode(Base):
    """One single-use recovery code for TOTP (FR-29). Hash only.

    The fourteenth table. Codes are shown once at enrolment; the row is
    marked used in the same conditional update that accepts it, so one
    code can never sign in twice, even in parallel requests.
    """

    __tablename__ = "recovery_codes"
    __table_args__ = (
        Index("recovery_codes_user_idx", "user_id"),
        Index("recovery_codes_hash_uq", "code_hash", unique=True),
    )

    id: Mapped[str] = mapped_column(String(16), primary_key=True)
    user_id: Mapped[str] = mapped_column(
        String(16), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    code_hash: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = _ts()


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
            "background_scene IS NULL OR background_scene IN ('cafe', 'parking', 'library')",
            name="kiosks_background_scene_ck",
        ),
        CheckConstraint(
            "context_type IN ('none', 'parking_plate', 'order_number', 'table', 'custom')",
            name="kiosks_context_type_ck",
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
    # A list of {"label": str, "amount_minor": int} with an optional
    # "duration_minutes": int (1..43200, stored only when set), at most
    # six. JSONB keeps the schema at fourteen tables; the list is always
    # replaced, never edited in place.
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

    # What the payment is for (FR-32): a vehicle plate, an order or table
    # number, a custom reference, or nothing. The customer enters the value
    # on the kiosk before a code is issued. context_label is the effective
    # label the customer was asked (the default for known types, staff text
    # for custom) and is NULL only when context_type is "none".
    context_type: Mapped[str] = mapped_column(
        String(16), nullable=False, server_default="none"
    )
    context_label: Mapped[str | None] = mapped_column(String(40), nullable=True)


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
        CheckConstraint(
            "context_type IS NULL OR context_type IN "
            "('parking_plate', 'order_number', 'table', 'custom')",
            name="payment_requests_context_type_ck",
        ),
        # A snapshot is whole or absent: never a value without its label.
        CheckConstraint(
            "(context_type IS NULL AND context_label IS NULL AND context_value IS NULL) "
            "OR (context_type IS NOT NULL AND context_label IS NOT NULL "
            "AND context_value IS NOT NULL)",
            name="payment_requests_context_ck",
        ),
        CheckConstraint(
            "duration_minutes IS NULL OR duration_minutes BETWEEN 1 AND 43200",
            name="payment_requests_duration_ck",
        ),
        CheckConstraint(
            "grace_minutes_snapshot BETWEEN 0 AND 43200",
            name="payment_requests_grace_ck",
        ),
        # A validity end only exists for a timed, approved payment.
        CheckConstraint(
            "valid_until IS NULL OR (duration_minutes IS NOT NULL "
            "AND status = 'paid' AND valid_until > issued_at)",
            name="payment_requests_valid_until_ck",
        ),
        Index("payment_requests_nonce_uq", "nonce", unique=True),
        UniqueConstraint("organisation_id", "ref", name="payment_requests_ref_uq"),
        # One idempotency key per kiosk issues at most one code; NULL
        # (no key supplied) rows never collide.
        UniqueConstraint(
            "kiosk_id", "issue_idempotency_key_hash",
            name="payment_requests_issue_idem_uq",
        ),
        Index("payment_requests_kiosk_time_idx", "kiosk_id", text("issued_at DESC")),
        Index("payment_requests_org_idx", "organisation_id"),
        # The operator console aggregates per organisation over a time window.
        Index(
            "payment_requests_org_issued_idx",
            "organisation_id", text("issued_at DESC"),
        ),
        # Dashboard search matches upper(context_value) exactly, so the
        # index is on that expression, not the raw (mixed-case custom) value.
        Index(
            "payment_requests_org_context_idx", "organisation_id",
            text("upper(context_value)"),
        ),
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
    # When the current "paying" claim was taken, and the hash of the
    # claim token that owns it. The reclaim lease runs from the claim
    # time, never from scanned_at: a phone may scan, wait minutes and
    # only then pay, and that first claim must not be stealable the
    # instant it is taken. Only the claim-token holder may finalise or
    # release the claim, so a stale holder whose lease was reclaimed
    # cannot overwrite the new holder's result.
    pay_claimed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    pay_claim_token_hash: Mapped[bytes | None] = mapped_column(
        LargeBinary, nullable=True
    )
    # Hash of the kiosk-supplied issue idempotency key (never the key
    # itself). A retry with the same key returns this same code
    # instead of issuing a second live one.
    issue_idempotency_key_hash: Mapped[bytes | None] = mapped_column(
        LargeBinary, nullable=True
    )
    # Set when the phone holder or the kiosk cancels the code. This
    # distinguishes a cancelled code from one that simply expired
    # unscanned, without overloading scanned_at.
    cancelled_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # Context snapshot at issue time (FR-32, FR-33). Database only: the
    # signed payload stays nine fields and never carries the value, so
    # changing the kiosk setting later cannot rewrite this history. Plates
    # are stored compact (ABC123) and grouped for display (ABC 123).
    context_type: Mapped[str | None] = mapped_column(String(16), nullable=True)
    context_label: Mapped[str | None] = mapped_column(String(40), nullable=True)
    context_value: Mapped[str | None] = mapped_column(String(20), nullable=True)
    # Timed-preset snapshot at issue time (staff check): the matched
    # preset's duration, or NULL for an untimed payment. Changing the
    # preset later cannot rewrite what this payment bought.
    # grace_minutes_snapshot is 10 for a timed parking plate, else 0,
    # frozen at issue so a later rule change cannot move old grace.
    # valid_until is set only when an approved payment is finalised:
    # paid time + duration. Declined and unpaid rows keep it NULL.
    # Stacked extensions are computed by services/staff_check.py from
    # duration + paid time, so this column stays the single-payment end.
    duration_minutes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    grace_minutes_snapshot: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    valid_until: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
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
    __table_args__ = (
        Index("security_events_org_time_idx", "organisation_id", text("created_at DESC")),
        # the cleanup on every event write looks rows up by hash expiry and
        # by age, so both predicates need their own index
        Index("security_events_source_hash_expiry_idx", "source_hash_expires_at"),
        Index("security_events_created_at_idx", "created_at"),
        CheckConstraint(
            "source_hash IS NULL OR source_hash ~ '^[0-9a-f]{16}$'",
            name="security_events_source_hash_ck",
        ),
        CheckConstraint(
            "(source_hash IS NULL AND source_hash_expires_at IS NULL)"
            " OR (source_hash IS NOT NULL AND source_hash_expires_at IS NOT NULL)",
            name="security_events_source_hash_expiry_ck",
        ),
    )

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
    # Deprecated: the raw address is no longer stored. The column is kept,
    # always NULL, so old rows and old code paths cannot resurrect it; the
    # migration scrubbed every value it held. Do not write or read it.
    source_ip: Mapped[str | None] = mapped_column(INET, nullable=True)
    # Pseudonymous source reference (security/ip.py): a daily-keyed hash of
    # the normalised address, bound to the organisation. Shown for 30 days,
    # then masked here and removed by the cleanup on event writes.
    source_hash: Mapped[str | None] = mapped_column(String(16), nullable=True)
    source_hash_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = _ts()

    @property
    def source_ref(self) -> str | None:
        """The display reference, or ``None`` when it must not be shown.

        Fail-closed: a missing or malformed hash, a missing expiry and an
        expiry that has passed all mask the reference, even if the cleanup
        has not removed the stored hash yet. A naive expiry is read as UTC.
        """
        if not self.source_hash or not re.fullmatch(r"[0-9a-f]{16}", self.source_hash):
            return None
        expires_at = self.source_hash_expires_at
        if expires_at is None:
            return None
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=timezone.utc)
        if expires_at <= datetime.now(timezone.utc):
            return None
        return f"src-{self.source_hash[:10]}"


class TrustedDevice(Base):
    """A shared tablet allowed to open the standalone staff check page.

    Enrolled only from a full password + TOTP session by an owner or a
    manager. Only the SHA-256 hash of the 256-bit device token is
    stored; the raw token lives in the device cookie only. The device
    authorises the standalone staff check page for this organisation
    and the enrolling user's live role and location scope, nothing
    else. It expires after 30 days and can be revoked at once.
    """

    __tablename__ = "trusted_devices"
    __table_args__ = (
        Index("trusted_devices_token_uq", "token_hash", unique=True),
        Index("trusted_devices_org_idx", "organisation_id"),
    )

    id: Mapped[str] = mapped_column(String(16), primary_key=True)
    organisation_id: Mapped[str] = mapped_column(
        String(16), ForeignKey("organisations.id"), nullable=False
    )
    created_by: Mapped[str] = mapped_column(
        String(16), ForeignKey("users.id"), nullable=False
    )
    label: Mapped[str] = mapped_column(String(80), nullable=False)
    token_hash: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    # The location scope the device was enrolled with, kept as a record.
    # Enforcement always uses the enrolling user's live scope.
    location_ids: Mapped[list] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )
    created_at: Mapped[datetime] = _ts()
    last_used_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    revoked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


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
