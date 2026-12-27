"""Per-organisation aggregates for the operator console (FR-30, SEC-17).

The operator previously saw no tenant detail at all. This module is the one
place that reads across tenants. It reads per-organisation aggregates
(counts and sums) plus organisation and estate metadata: name, id, status,
plan label, creation time, member counts by role, pending-invite count,
kiosk/location counts and health, image storage size, audit-action count,
signing-key age and last activity. It never selects a payment reference, a
description, a context value, an address or a tenant staff email, so the
/ops page cannot show who paid or what for. The purpose is capacity, abuse
spotting and the pricing proposal; plan changes made from the page are
audited.

Money wording matters: the gateway is simulated, so approved volume is
labelled "Approved volume (simulated)" everywhere it is shown. It is not
revenue. Amounts in different currencies are never added together: euro is
the primary currency, and any other currency is reported separately.

Definitions, so the numbers can be explained:
- Every window is bounded above by now, so future-dated rows never count.
  Approved volume / count / average and declines count transactions by
  their created_at inside the window. Average ticket is the euro volume
  divided by the number of approved euro transactions, and the count shown
  beside the euro volume is that euro count; an all-currency count is
  labelled as such.
- The funnel follows the cohort of codes issued inside the window:
  issued, then scanned (scanned_at set, or a status that can only be
  reached by scanning), then paid (status paid). Expired counts cohort
  codes whose status is expired, plus codes still in issued status whose
  expires_at has passed (nobody scanned them, so nothing moved them to
  expired). The funnel is shown as counts only, with no conversion
  percentage: a short-lived demo cohort would make a rate look precise
  when it is not a measured customer outcome.
- Security events count by created_at inside the window. A bad_signature
  event's organisation is only claimed by an unverified payload, so it is
  never attributed to that organisation: per-organisation counts and last
  activity exclude bad_signature events. Totals are split three ways so
  they add up without mixing populations: attributed events of non-demo
  organisations (the platform totals), attributed events of demo
  organisations (the separate demo subtotal), and unattributed events
  (no organisation, plus every bad_signature event, claimed or not).
  The 7-day security counts use the same three-way split.
- Platform totals cover non-demo organisations only. Demo organisations
  are aggregated into a separate demo subtotal, shown beside the totals
  and never added into them, so a page with only demo data does not read
  as zero activity. Search filters the organisation rows only; totals
  and the demo subtotal always describe the whole platform.
- Active kiosks, locations and members, the plan, the estimated
  subscription value and last activity are current values, not windowed.
  A billable kiosk is an active kiosk at an active location of an active
  organisation; only billable kiosks feed the estimated subscription
  value, while the active-kiosk count stays a plain estate count.
  Last activity is the newest of code issue, transaction, attributed
  security event and kiosk last-seen, never in the future.

Each aggregate is its own grouped query. Joining payments, kiosks and
members into one query would multiply rows and double-count sums, so the
results are merged in Python by organisation id instead.
"""

from dataclasses import dataclass, field
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import case, func, or_, select, union_all
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import (
    AuditLog,
    Invitation,
    Kiosk,
    Location,
    Membership,
    Organisation,
    PaymentRequest,
    SecurityEvent,
    SigningKey,
    Transaction,
)
from . import plans
from .events import BAD_SIGNATURE

WINDOWS: tuple[str, ...] = ("today", "7d", "30d", "all")
WINDOW_LABELS = {
    "today": "Today",
    "7d": "Last 7 days",
    "30d": "Last 30 days",
    "all": "All time",
}
DEFAULT_WINDOW = "30d"
SORTS: tuple[str, ...] = ("volume", "activity", "name")
SORT_LABELS = {
    "volume": "EUR volume",
    "activity": "activity",
    "name": "name",
}
DEFAULT_SORT = "volume"
PRIMARY_CURRENCY = "EUR"
LOCAL_ZONE = ZoneInfo("Europe/Vilnius")

# Statuses a code can only reach after a customer scanned it.
_SCANNED_STATUSES = ("scanned", "paying", "paid", "declined")


def window_start(window: str, now: datetime) -> datetime | None:
    """Start of a window, or None for all time. "Today" is a Vilnius day."""
    if window == "all":
        return None
    if window == "today":
        local_day = now.astimezone(LOCAL_ZONE).date()
        return datetime.combine(local_day, time.min, tzinfo=LOCAL_ZONE)
    if window == "7d":
        return now - timedelta(days=7)
    # "30d" and anything unknown fall back to the default window.
    return now - timedelta(days=30)


@dataclass
class CurrencyTotals:
    approved_count: int = 0
    approved_volume_minor: int = 0
    declined_count: int = 0


@dataclass
class OrgMetrics:
    organisation_id: str
    name: str
    status: str
    plan: str
    created_at: datetime
    is_demo: bool = False
    # Transactions inside the window. Volume and average are euro only.
    approved_volume_minor: int = 0
    approved_count: int = 0  # all currencies
    approved_eur_count: int = 0
    declined_count: int = 0  # all currencies
    other_currencies: dict[str, CurrencyTotals] = field(default_factory=dict)
    # Funnel cohort: codes issued inside the window.
    issued: int = 0
    scanned: int = 0
    paid: int = 0
    expired: int = 0
    # Attributed events only: bad_signature claims are unverified.
    security_events: int = 0
    # Current values, not windowed.
    active_kiosks: int = 0
    # Active kiosk + active location + active organisation: what the
    # estimated subscription value is priced on.
    billable_kiosks: int = 0
    active_locations: int = 0
    # Active location of an active organisation: priced into estimate.
    billable_locations: int = 0
    active_members: int = 0
    last_activity_at: datetime | None = None
    # Estate health and plan fit (current values unless stated).
    total_locations: int = 0
    total_kiosks: int = 0
    disabled_kiosks: int = 0
    revoked_kiosks: int = 0
    stale_kiosks: int = 0  # active, seen before, and not seen in 7 days
    never_connected_kiosks: int = 0  # active and never seen yet
    members_by_role: dict[str, int] = field(default_factory=dict)
    pending_invites: int = 0
    codes_this_month: int = 0  # Vilnius calendar month, for plan usage
    last_paid_at: datetime | None = None
    last_security_at: datetime | None = None
    top_security_type: str | None = None
    top_security_count: int = 0
    signing_key_created_at: datetime | None = None
    storage_bytes: int = 0  # logo + kiosk background images in the DB
    audit_actions_30d: int = 0
    stuck_paying: int = 0  # in paying state over 10 minutes

    @property
    def plan_info(self) -> plans.Plan:
        # The Plan object for the stored plan label.
        return plans.get_plan(self.plan)

    @property
    def average_ticket_minor(self) -> int | None:
        # Average approved euro payment in minor units, or None.
        if self.approved_eur_count == 0:
            return None
        return round(self.approved_volume_minor / self.approved_eur_count)

    @property
    def decline_rate(self) -> float | None:
        # Declined share of finished transactions, or None.
        total = self.approved_count + self.declined_count
        return self.declined_count / total if total else None

    @property
    def scan_rate(self) -> float | None:
        # Scanned share of issued codes, or None.
        return self.scanned / self.issued if self.issued else None

    @property
    def estimated_subscription_minor(self) -> int:
        # Proposed monthly price for this organisation's estate.
        return plans.estimated_monthly_minor(
            self.plan, self.billable_kiosks, self.billable_locations
        )

    @property
    def codes_limit(self) -> int | None:
        """No code limit is proposed or enforced."""
        return None

    @property
    def codes_usage_rate(self) -> float | None:
        # Usage against the proposed code limit; always None today.
        limit = self.codes_limit
        return self.codes_this_month / limit if limit else None

    @property
    def over_plan_limit(self) -> bool:
        """Past a proposed limit. Nothing is enforced; this is a flag."""
        plan = self.plan_info
        if self.codes_limit is not None and self.codes_this_month > self.codes_limit:
            return True
        if plan.max_locations is not None and self.active_locations > plan.max_locations:
            return True
        if plan.max_kiosks is not None and self.active_kiosks > plan.max_kiosks:
            return True
        if plan.max_users is not None and self.active_members > plan.max_users:
            return True
        return False

    @property
    def near_proposed_limit(self) -> bool:
        """At 80%+ of the proposed code limit but not over any limit.

        A flag for a plan conversation only: no billing is connected, so
        this is never an "upgrade" the organisation has made or owes.
        Organisations already over a limit are counted separately.
        """
        if self.plan_info.key == "business" or self.over_plan_limit:
            return False
        rate = self.codes_usage_rate
        return rate is not None and rate >= 0.8

    def is_dormant(self, now: datetime) -> bool:
        """No activity for 30 days, or never; new orgs are not dormant."""
        if self.created_at > now - timedelta(days=30):
            return False
        return (
            self.last_activity_at is None
            or self.last_activity_at < now - timedelta(days=30)
        )

    def signing_key_age_days(self, now: datetime) -> int | None:
        # Days since the active signing key was made, or None.
        if self.signing_key_created_at is None:
            return None
        return max(0, (now - self.signing_key_created_at).days)


@dataclass
class PlatformTotals:
    organisations: int = 0
    approved_volume_minor: int = 0  # euro only
    approved_count: int = 0
    approved_eur_count: int = 0
    declined_count: int = 0
    other_currencies: dict[str, CurrencyTotals] = field(default_factory=dict)
    issued: int = 0
    scanned: int = 0
    paid: int = 0
    expired: int = 0
    # Attributed events of the organisations in this aggregate only
    # (non-demo for platform totals, demo for the demo subtotal).
    security_events: int = 0
    # Platform totals only: no organisation, or bad_signature (organisation
    # only claimed by an unverified payload). Separate from, and never
    # added into, either attributed count; the three counts sum to every
    # event in the window. Always zero on the demo subtotal.
    unattributed_security_events: int = 0
    unattributed_security_events_7d: int = 0
    active_kiosks: int = 0
    billable_kiosks: int = 0
    total_kiosks: int = 0  # every enrolled kiosk, any status
    active_locations: int = 0
    billable_locations: int = 0
    active_members: int = 0
    estimated_subscription_minor: int = 0
    organisations_by_status: dict[str, int] = field(default_factory=dict)
    organisations_by_plan: dict[str, int] = field(default_factory=dict)
    billable_kiosks_by_plan: dict[str, int] = field(default_factory=dict)
    # Labelled with a proposed paid plan (Pro/Business). A label only:
    # no billing is connected, so none of these organisations is paying.
    proposed_paid_plan_organisations: int = 0
    dormant_organisations: int = 0
    stale_kiosks: int = 0
    never_connected_kiosks: int = 0
    over_limit_organisations: int = 0
    near_proposed_limit_organisations: int = 0
    pending_invites: int = 0
    codes_this_month: int = 0
    security_events_7d: int = 0
    storage_bytes: int = 0
    stuck_paying: int = 0

    @property
    def average_ticket_minor(self) -> int | None:
        # Average approved euro payment across the platform, or None.
        if self.approved_eur_count == 0:
            return None
        return round(self.approved_volume_minor / self.approved_eur_count)

    @property
    def decline_rate(self) -> float | None:
        # Declined share of finished transactions, or None.
        total = self.approved_count + self.declined_count
        return self.declined_count / total if total else None



@dataclass
class OpsReport:
    window: str
    sort: str
    rows: list[OrgMetrics]
    # Non-demo organisations only, unfiltered by search.
    totals: PlatformTotals
    # Demo organisations only, shown separately, never in totals.
    demo_totals: PlatformTotals


def _within(column, start: datetime | None, now: datetime):
    """Window bounds: at or after the start, never after now."""
    bounds = [column <= now]
    if start is not None:
        bounds.append(column >= start)
    return bounds


async def collect(
    session: AsyncSession,
    *,
    window: str = DEFAULT_WINDOW,
    sort: str = DEFAULT_SORT,
    now: datetime | None = None,
    search: str = "",
) -> OpsReport:
    """Aggregate every organisation. Unknown window/sort fall back safely."""
    if window not in WINDOWS:
        window = DEFAULT_WINDOW
    if sort not in SORTS:
        sort = DEFAULT_SORT
    now = now or datetime.now(timezone.utc)
    start = window_start(window, now)

    # Columns only: never load the logo blob, and never a tenant record.
    org_rows = (
        await session.execute(
            select(
                Organisation.id, Organisation.name, Organisation.status,
                Organisation.plan, Organisation.created_at, Organisation.is_demo,
            ).order_by(Organisation.created_at)
        )
    ).all()
    by_id: dict[str, OrgMetrics] = {
        row.id: OrgMetrics(
            organisation_id=row.id, name=row.name, status=row.status,
            plan=row.plan, created_at=row.created_at, is_demo=row.is_demo,
        )
        for row in org_rows
    }

    # Approved and declined transactions, grouped by currency so amounts in
    # different currencies are never added together.
    tx_rows = (
        await session.execute(
            select(
                PaymentRequest.organisation_id,
                PaymentRequest.currency,
                Transaction.status,
                func.count().label("n"),
                func.coalesce(func.sum(Transaction.amount_minor), 0).label("volume"),
            )
            .join(PaymentRequest, PaymentRequest.id == Transaction.payment_request_id)
            .where(*_within(Transaction.created_at, start, now))
            .group_by(
                PaymentRequest.organisation_id,
                PaymentRequest.currency,
                Transaction.status,
            )
        )
    ).all()
    for org_id, currency, status, n, volume in tx_rows:
        row = by_id.get(org_id)
        if row is None:
            continue
        if currency == PRIMARY_CURRENCY:
            if status == "approved":
                row.approved_volume_minor += int(volume)
                row.approved_eur_count += int(n)
                row.approved_count += int(n)
            else:
                row.declined_count += int(n)
        else:
            other = row.other_currencies.setdefault(currency, CurrencyTotals())
            if status == "approved":
                other.approved_count += int(n)
                other.approved_volume_minor += int(volume)
                row.approved_count += int(n)
            else:
                other.declined_count += int(n)
                row.declined_count += int(n)

    # Funnel cohort: codes issued inside the window.
    scanned_case = case(
        (
            PaymentRequest.scanned_at.is_not(None)
            | PaymentRequest.status.in_(_SCANNED_STATUSES),
            1,
        ),
        else_=0,
    )
    # A code nobody scanned stays in issued status past its expiry, so
    # expired is the stored status or an issued code whose time has run out.
    expired_case = case(
        (
            (PaymentRequest.status == "expired")
            | (
                (PaymentRequest.status == "issued")
                & (PaymentRequest.expires_at <= now)
            ),
            1,
        ),
        else_=0,
    )
    funnel_rows = (
        await session.execute(
            select(
                PaymentRequest.organisation_id,
                func.count().label("issued"),
                func.coalesce(func.sum(scanned_case), 0).label("scanned"),
                func.coalesce(
                    func.sum(case((PaymentRequest.status == "paid", 1), else_=0)), 0
                ).label("paid"),
                func.coalesce(func.sum(expired_case), 0).label("expired"),
            )
            .where(*_within(PaymentRequest.issued_at, start, now))
            .group_by(PaymentRequest.organisation_id)
        )
    ).all()
    for org_id, issued, scanned, paid, expired in funnel_rows:
        row = by_id.get(org_id)
        if row is None:
            continue
        row.issued, row.scanned = int(issued), int(scanned)
        row.paid, row.expired = int(paid), int(expired)

    # Per-organisation events are attributed ones only. A bad_signature
    # row's organisation comes from a payload that failed verification, so
    # anyone could forge events against another tenant; those rows count
    # only in the platform unattributed subset below.
    security_rows = (
        await session.execute(
            select(SecurityEvent.organisation_id, func.count())
            .where(
                SecurityEvent.organisation_id.is_not(None),
                SecurityEvent.type != BAD_SIGNATURE,
                *_within(SecurityEvent.created_at, start, now),
            )
            .group_by(SecurityEvent.organisation_id)
        )
    ).all()
    for org_id, n in security_rows:
        if org_id in by_id:
            by_id[org_id].security_events = int(n)
    unattributed_security_events = (
        await session.execute(
            select(func.count())
            .select_from(SecurityEvent)
            .where(
                or_(
                    SecurityEvent.organisation_id.is_(None),
                    SecurityEvent.type == BAD_SIGNATURE,
                ),
                *_within(SecurityEvent.created_at, start, now),
            )
        )
    ).scalar_one()

    # Current estate: one grouped query per table, so counts cannot multiply
    # each other through a join.
    # Active is the estate count. Billable additionally needs the kiosk's
    # location and organisation active, so a suspended tenant or a closed
    # location is not priced into the subscription estimate.
    billable_case = case(
        (
            (Kiosk.status == "active")
            & (Location.status == "active")
            & (Location.organisation_id == Kiosk.organisation_id)
            & (Organisation.status == "active"),
            1,
        ),
        else_=0,
    )
    kiosk_rows = (
        await session.execute(
            select(
                Kiosk.organisation_id,
                func.coalesce(
                    func.sum(case((Kiosk.status == "active", 1), else_=0)), 0
                ),
                func.coalesce(func.sum(billable_case), 0),
            )
            .join(Location, Location.id == Kiosk.location_id)
            .join(Organisation, Organisation.id == Kiosk.organisation_id)
            .group_by(Kiosk.organisation_id)
        )
    ).all()
    for org_id, active, billable in kiosk_rows:
        if org_id in by_id:
            by_id[org_id].active_kiosks = int(active)
            by_id[org_id].billable_kiosks = int(billable)

    location_rows = (
        await session.execute(
            select(
                Location.organisation_id,
                func.coalesce(
                    func.sum(case((Location.status == "active", 1), else_=0)), 0
                ),
                func.coalesce(
                    func.sum(
                        case(
                            (
                                (Location.status == "active")
                                & (Organisation.status == "active"),
                                1,
                            ),
                            else_=0,
                        )
                    ),
                    0,
                ),
            )
            .join(Organisation, Organisation.id == Location.organisation_id)
            .group_by(Location.organisation_id)
        )
    ).all()
    for org_id, n, billable_n in location_rows:
        if org_id in by_id:
            by_id[org_id].active_locations = int(n)
            by_id[org_id].billable_locations = int(billable_n)

    member_rows = (
        await session.execute(
            select(Membership.organisation_id, func.count())
            .where(Membership.deactivated_at.is_(None))
            .group_by(Membership.organisation_id)
        )
    ).all()
    for org_id, n in member_rows:
        if org_id in by_id:
            by_id[org_id].active_members = int(n)

    # Last activity across all time, as a union so each source is counted
    # once and no join can inflate anything.
    activity = union_all(
        select(
            PaymentRequest.organisation_id.label("org_id"),
            PaymentRequest.issued_at.label("at"),
        ),
        select(
            PaymentRequest.organisation_id.label("org_id"),
            Transaction.created_at.label("at"),
        ).join(PaymentRequest, PaymentRequest.id == Transaction.payment_request_id),
        # Attributed events only, as in the count: a forged bad_signature
        # claim must not move another tenant's last activity.
        select(
            SecurityEvent.organisation_id.label("org_id"),
            SecurityEvent.created_at.label("at"),
        ).where(
            SecurityEvent.organisation_id.is_not(None),
            SecurityEvent.type != BAD_SIGNATURE,
        ),
        select(
            Kiosk.organisation_id.label("org_id"),
            Kiosk.last_seen_at.label("at"),
        ).where(Kiosk.last_seen_at.is_not(None)),
    ).subquery()
    activity_rows = (
        await session.execute(
            select(activity.c.org_id, func.max(activity.c.at))
            .where(activity.c.at <= now)
            .group_by(activity.c.org_id)
        )
    ).all()
    for org_id, at in activity_rows:
        if org_id in by_id:
            by_id[org_id].last_activity_at = at

    # ---- More operator data: estate health, plan fit, attention flags.
    # Each aggregate is its own grouped query; no tenant record is selected.
    stale_before = now - timedelta(days=7)
    kiosk_health = (
        await session.execute(
            select(
                Kiosk.organisation_id,
                func.count(),
                func.coalesce(func.sum(case((Kiosk.status == "disabled", 1), else_=0)), 0),
                func.coalesce(func.sum(case((Kiosk.status == "revoked", 1), else_=0)), 0),
                func.coalesce(func.sum(case((
                    (Kiosk.status == "active")
                    & Kiosk.last_seen_at.is_(None),
                    1), else_=0)), 0),
                func.coalesce(func.sum(case((
                    (Kiosk.status == "active")
                    & Kiosk.last_seen_at.is_not(None)
                    & (Kiosk.last_seen_at < stale_before),
                    1), else_=0)), 0),
                func.coalesce(func.sum(func.octet_length(Kiosk.background_image)), 0),
            ).group_by(Kiosk.organisation_id)
        )
    ).all()
    for org_id, total, disabled, revoked, never, stale, bg_bytes in kiosk_health:
        if org_id in by_id:
            r = by_id[org_id]
            r.total_kiosks, r.disabled_kiosks = int(total), int(disabled)
            r.revoked_kiosks = int(revoked)
            r.never_connected_kiosks = int(never)
            r.stale_kiosks = int(stale)
            r.storage_bytes += int(bg_bytes or 0)

    loc_totals = (
        await session.execute(
            select(Location.organisation_id, func.count()).group_by(Location.organisation_id)
        )
    ).all()
    for org_id, n in loc_totals:
        if org_id in by_id:
            by_id[org_id].total_locations = int(n)

    role_rows = (
        await session.execute(
            select(Membership.organisation_id, Membership.role, func.count())
            .where(Membership.deactivated_at.is_(None))
            .group_by(Membership.organisation_id, Membership.role)
        )
    ).all()
    for org_id, role, n in role_rows:
        if org_id in by_id:
            by_id[org_id].members_by_role[role] = int(n)

    invite_rows = (
        await session.execute(
            select(Invitation.organisation_id, func.count())
            .where(Invitation.used_at.is_(None), Invitation.expires_at > now)
            .group_by(Invitation.organisation_id)
        )
    ).all()
    for org_id, n in invite_rows:
        if org_id in by_id:
            by_id[org_id].pending_invites = int(n)

    # Codes this Vilnius calendar month: the plan-usage basis.
    local_now = now.astimezone(LOCAL_ZONE)
    month_start = datetime.combine(
        local_now.date().replace(day=1), time.min, tzinfo=LOCAL_ZONE
    )
    month_rows = (
        await session.execute(
            select(PaymentRequest.organisation_id, func.count())
            .where(PaymentRequest.issued_at >= month_start, PaymentRequest.issued_at <= now)
            .group_by(PaymentRequest.organisation_id)
        )
    ).all()
    for org_id, n in month_rows:
        if org_id in by_id:
            by_id[org_id].codes_this_month = int(n)

    last_paid = (
        await session.execute(
            select(PaymentRequest.organisation_id, func.max(Transaction.created_at))
            .join(PaymentRequest, PaymentRequest.id == Transaction.payment_request_id)
            .where(Transaction.status == "approved", Transaction.created_at <= now)
            .group_by(PaymentRequest.organisation_id)
        )
    ).all()
    for org_id, at in last_paid:
        if org_id in by_id:
            by_id[org_id].last_paid_at = at

    # Attributed security detail: last event and most common type.
    sec_detail = (
        await session.execute(
            select(
                SecurityEvent.organisation_id, SecurityEvent.type,
                func.count(), func.max(SecurityEvent.created_at),
            )
            .where(
                SecurityEvent.organisation_id.is_not(None),
                SecurityEvent.type != BAD_SIGNATURE,
                SecurityEvent.created_at <= now,
            )
            .group_by(SecurityEvent.organisation_id, SecurityEvent.type)
        )
    ).all()
    for org_id, type_, n, at in sec_detail:
        if org_id not in by_id:
            continue
        r = by_id[org_id]
        if r.last_security_at is None or (at and at > r.last_security_at):
            r.last_security_at = at
        if int(n) > r.top_security_count:
            r.top_security_count, r.top_security_type = int(n), type_

    # 7-day security counts, split the same way as the window counts:
    # attributed non-demo, attributed demo, and unattributed.
    security_7d_rows = (
        await session.execute(
            select(Organisation.is_demo, func.count())
            .select_from(SecurityEvent)
            .join(Organisation, Organisation.id == SecurityEvent.organisation_id)
            .where(
                SecurityEvent.type != BAD_SIGNATURE,
                SecurityEvent.created_at >= now - timedelta(days=7),
                SecurityEvent.created_at <= now,
            )
            .group_by(Organisation.is_demo)
        )
    ).all()
    security_events_7d = {bool(is_demo): int(n) for is_demo, n in security_7d_rows}
    unattributed_security_events_7d = (
        await session.execute(
            select(func.count()).select_from(SecurityEvent).where(
                or_(
                    SecurityEvent.organisation_id.is_(None),
                    SecurityEvent.type == BAD_SIGNATURE,
                ),
                SecurityEvent.created_at >= now - timedelta(days=7),
                SecurityEvent.created_at <= now,
            )
        )
    ).scalar_one()

    key_rows = (
        await session.execute(
            select(Organisation.id, SigningKey.created_at,
                   func.coalesce(func.octet_length(Organisation.logo_image), 0))
            .outerjoin(SigningKey, SigningKey.key_id == Organisation.signing_key_id)
        )
    ).all()
    for org_id, key_at, logo_bytes in key_rows:
        if org_id in by_id:
            by_id[org_id].signing_key_created_at = key_at
            by_id[org_id].storage_bytes += int(logo_bytes or 0)

    audit_rows = (
        await session.execute(
            select(AuditLog.organisation_id, func.count())
            .where(
                AuditLog.organisation_id.is_not(None),
                AuditLog.created_at >= now - timedelta(days=30),
                AuditLog.created_at <= now,
            )
            .group_by(AuditLog.organisation_id)
        )
    ).all()
    for org_id, n in audit_rows:
        if org_id in by_id:
            by_id[org_id].audit_actions_30d = int(n)


    stuck_rows = (
        await session.execute(
            select(PaymentRequest.organisation_id, func.count())
            .where(
                PaymentRequest.status == "paying",
                # Stuck means the claim is old, not the scan: a phone
                # may scan, wait, and only then pay.
                func.coalesce(
                    PaymentRequest.pay_claimed_at, PaymentRequest.scanned_at
                ).is_not(None),
                func.coalesce(
                    PaymentRequest.pay_claimed_at, PaymentRequest.scanned_at
                ) < now - timedelta(minutes=10),
            )
            .group_by(PaymentRequest.organisation_id)
        )
    ).all()
    for org_id, n in stuck_rows:
        if org_id in by_id:
            by_id[org_id].stuck_paying = int(n)


    rows = list(by_id.values())

    def aggregate(subset: list[OrgMetrics]) -> PlatformTotals:
        """Sum one population (non-demo totals, or the demo subtotal)."""
        agg = PlatformTotals(organisations=len(subset))
        for row in subset:
            agg.approved_volume_minor += row.approved_volume_minor
            agg.approved_count += row.approved_count
            agg.approved_eur_count += row.approved_eur_count
            agg.declined_count += row.declined_count
            agg.issued += row.issued
            agg.scanned += row.scanned
            agg.paid += row.paid
            agg.expired += row.expired
            agg.security_events += row.security_events
            agg.active_kiosks += row.active_kiosks
            agg.billable_kiosks += row.billable_kiosks
            agg.total_kiosks += row.total_kiosks
            agg.active_locations += row.active_locations
            agg.billable_locations += row.billable_locations
            agg.active_members += row.active_members
            agg.estimated_subscription_minor += row.estimated_subscription_minor
            for currency, other in row.other_currencies.items():
                total_other = agg.other_currencies.setdefault(
                    currency, CurrencyTotals()
                )
                total_other.approved_count += other.approved_count
                total_other.approved_volume_minor += other.approved_volume_minor
                total_other.declined_count += other.declined_count
            agg.organisations_by_status[row.status] = (
                agg.organisations_by_status.get(row.status, 0) + 1
            )
            agg.organisations_by_plan[row.plan] = (
                agg.organisations_by_plan.get(row.plan, 0) + 1
            )
            agg.billable_kiosks_by_plan[row.plan] = (
                agg.billable_kiosks_by_plan.get(row.plan, 0) + row.billable_kiosks
            )
            if row.plan != "free":
                agg.proposed_paid_plan_organisations += 1
            if row.is_dormant(now):
                agg.dormant_organisations += 1
            agg.stale_kiosks += row.stale_kiosks
            agg.never_connected_kiosks += row.never_connected_kiosks
            if row.over_plan_limit:
                agg.over_limit_organisations += 1
            if row.near_proposed_limit:
                agg.near_proposed_limit_organisations += 1
            agg.pending_invites += row.pending_invites
            agg.codes_this_month += row.codes_this_month
            agg.storage_bytes += row.storage_bytes
            agg.stuck_paying += row.stuck_paying
        return agg

    # Platform totals are non-demo only; demo activity is a separate
    # subtotal, never added in and never silently dropped. Unattributed
    # security events belong to neither population and stay separate.
    totals = aggregate([r for r in rows if not r.is_demo])
    demo_totals = aggregate([r for r in rows if r.is_demo])
    totals.security_events_7d = security_events_7d.get(False, 0)
    demo_totals.security_events_7d = security_events_7d.get(True, 0)
    totals.unattributed_security_events = int(unattributed_security_events)
    totals.unattributed_security_events_7d = int(
        unattributed_security_events_7d
    )

    if sort == "name":
        rows.sort(key=lambda r: (r.name.casefold(), r.organisation_id))
    elif sort == "activity":
        rows.sort(
            key=lambda r: (
                r.last_activity_at is None,
                -(r.last_activity_at.timestamp()) if r.last_activity_at else 0.0,
                r.name.casefold(),
            )
        )
    else:  # volume
        rows.sort(
            key=lambda r: (-r.approved_volume_minor, r.name.casefold(), r.organisation_id)
        )

    if search.strip():
        needle = search.strip().casefold()
        rows = [
            r for r in rows
            if needle in r.name.casefold() or needle in r.organisation_id.casefold()
        ]
    return OpsReport(
        window=window, sort=sort, rows=rows, totals=totals,
        demo_totals=demo_totals,
    )
