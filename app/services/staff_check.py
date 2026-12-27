"""Staff check: is this plate / order / table paid, and until when?

One exact, organisation- and location-scoped lookup over approved
payments for one context value. The chain maths is pure
(``evaluate``) so stacking, grace and expiry can be tested without a
database; ``check`` is the scoped query that feeds it.

Rules (small version, locked):
- Timed payments (a duration was snapshotted at issue) stack in paid
  order: each one extends coverage to
  ``max(paid_at, coverage_end) + duration``. Buying an extension
  early therefore adds its full duration after the current end;
  buying after expiry starts again from the new paid time.
- Grace is the snapshotted grace of the last timed payment in the
  current segment (10 minutes for a timed parking plate, else 0).
- States: PAID, GRACE, EXPIRED, UNKNOWN (paid today with no
  duration, so no end can be shown), NO_PAYMENT. A duplicate overlay
  flags several untimed payments today, or several timed payments
  counted together in the current segment.
- Untimed payments count only today (Europe/Vilnius). Timed payments
  are looked back 30 days, but an expired result is only shown for
  7 days after coverage ended; older than that reads as no payment.
- This is a lookup, not proof: the page wording says so, and nothing
  here issues a fine or confirms non-payment.
"""

from dataclasses import dataclass, field
from datetime import datetime, time as clock_time, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from .. import access
from ..access import Ctx
from ..models import Kiosk, Location, PaymentRequest, Transaction
from . import kiosk_context

VILNIUS = ZoneInfo("Europe/Vilnius")
TIMED_LOOKBACK = timedelta(days=30)
EXPIRED_DISPLAY = timedelta(days=7)
MAX_ROWS = 500

PAID = "PAID"
GRACE = "GRACE"
EXPIRED = "EXPIRED"
UNKNOWN = "UNKNOWN"
NO_PAYMENT = "NO_PAYMENT"

CONTEXT_ORDER = ("parking_plate", "order_number", "table", "custom")
CHECK_DEFAULT_LABELS = {
    "parking_plate": "Vehicle plate",
    "order_number": "Order number",
    "table": "Table number",
    "custom": "Custom reference",
}


def context_label(context_type: str, context_label: str | None = None) -> str:
    """The label staff see for one context type.

    A custom label stored on the kiosk (for example "Print job code") is
    kept exactly. Known types use their stored label or the standard one.
    """
    label = (context_label or "").strip()
    if label:
        return label
    return CHECK_DEFAULT_LABELS.get(context_type) or context_type


def context_choice(context_type: str, label: str | None = None) -> dict:
    """Everything the staff check page needs for one context type."""
    nice = context_label(context_type, label)
    return {
        "value": context_type,
        "type": context_type,
        "label": nice,
        "example": kiosk_context.example_value(context_type, nice),
        "placeholder": kiosk_context.placeholder_for(context_type, nice),
        "help": kiosk_context.help_text(context_type, nice),
        "inputmode": (
            "numeric" if kiosk_context.INPUT_MODES.get(context_type) == "numeric"
            else "text"
        ),
    }


def label_from_options(options: list[dict], context_type: str) -> str:
    """The selected label, or the standard label when a type is not listed."""
    for option in options:
        if option.get("value") == context_type:
            return option["label"]
    return context_label(context_type)


async def context_options(
    session: AsyncSession, ctx: Ctx, *, include_all: bool = False
) -> list[dict]:
    """Context types configured on this organisation's kiosks in scope.

    The organisation type is not stored; what the kiosks ask for is the
    real setting. The standalone page shows only the configured types,
    while the dashboard may keep every type available. With no configured
    context at all, all four types remain available as before.
    """
    stmt = (
        select(Kiosk.context_type, Kiosk.context_label)
        .where(
            Kiosk.organisation_id == ctx.org_id,
            Kiosk.context_type.in_(CONTEXT_ORDER),
        )
        .order_by(Kiosk.name, Kiosk.id)
    )
    stmt = access.location_filter(ctx, stmt, Kiosk.location_id)
    rows = (await session.execute(stmt)).all()
    chosen: dict[str, str] = {}
    for kind, stored in rows:
        if kind not in CONTEXT_ORDER:
            continue
        if kind not in chosen:
            chosen[kind] = context_label(kind, stored)
        elif (
            kind == "custom"
            and kiosk_context.is_print_job(kind, stored)
            and not kiosk_context.is_print_job(kind, chosen[kind])
        ):
            chosen[kind] = context_label(kind, stored)
    if not chosen:
        chosen = dict(CHECK_DEFAULT_LABELS)
    ordered = [kind for kind in CONTEXT_ORDER if kind in chosen]
    if include_all and len(ordered) < len(CONTEXT_ORDER):
        ordered += [kind for kind in CONTEXT_ORDER if kind not in chosen]
        chosen.update({
            kind: CHECK_DEFAULT_LABELS[kind]
            for kind in CONTEXT_ORDER if kind not in chosen
        })
    return [context_choice(kind, chosen.get(kind)) for kind in ordered]


def _aware(value: datetime) -> datetime:
    # Treat a datetime without a zone as UTC.
    return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)


def _valid_minutes(value) -> int | None:
    # Return the duration when it is a valid 1 to 43200 minutes, else None.
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if 1 <= value <= 43200 else None


def _valid_grace(value) -> int:
    # Return the grace minutes when valid, else 0.
    if isinstance(value, bool) or not isinstance(value, int):
        return 0
    return value if 0 <= value <= 43200 else 0


@dataclass(frozen=True)
class CheckPayment:
    """One approved payment, as the chain maths needs it."""

    paid_at: datetime
    duration_minutes: int | None = None
    grace_minutes: int = 0
    amount_minor: int | None = None
    currency: str = "EUR"
    description: str | None = None
    location_name: str | None = None
    kiosk_name: str | None = None
    reference: str | None = None

    @property
    def timed(self) -> bool:
        # True when this payment has a valid duration.
        return _valid_minutes(self.duration_minutes) is not None


@dataclass(frozen=True)
class CheckResult:
    state: str
    checked_at: datetime
    coverage_start: datetime | None = None
    coverage_end: datetime | None = None
    grace_end: datetime | None = None
    grace_minutes: int = 0
    timed_count: int = 0          # timed payments in the current segment
    untimed_today_count: int = 0
    latest_paid_at: datetime | None = None
    latest: CheckPayment | None = None
    payments: tuple[CheckPayment, ...] = field(default_factory=tuple)

    @property
    def duplicate(self) -> bool:
        """Overlay: several untimed today, or timed counted together."""
        return self.untimed_today_count > 1 or self.timed_count > 1

    @property
    def duplicate_untimed(self) -> bool:
        # True when more than one untimed payment was made today.
        return self.untimed_today_count > 1


def today_window(now: datetime) -> tuple[datetime, datetime]:
    """Today in Europe/Vilnius as UTC bounds."""
    local_day = _aware(now).astimezone(VILNIUS).date()
    first = datetime.combine(local_day, clock_time.min, tzinfo=VILNIUS)
    last = first + timedelta(days=1)
    return first.astimezone(timezone.utc), last.astimezone(timezone.utc)


def evaluate(payments, *, now: datetime) -> CheckResult:
    """Pure chain over approved payments. See the module docstring."""
    now = _aware(now)
    today_first, today_last = today_window(now)
    rows = [
        payment for payment in payments
        if _aware(payment.paid_at) <= now
    ]
    rows.sort(key=lambda payment: (_aware(payment.paid_at), payment.reference or ""))

    timed = [
        payment for payment in rows
        if payment.timed and _aware(payment.paid_at) >= now - TIMED_LOOKBACK
    ]
    untimed_today = [
        payment for payment in rows
        if not payment.timed
        and today_first <= _aware(payment.paid_at) < today_last
    ]

    coverage_start: datetime | None = None
    coverage_end: datetime | None = None
    grace_minutes = 0
    segment_count = 0
    for payment in timed:
        paid_at = _aware(payment.paid_at)
        duration = timedelta(minutes=_valid_minutes(payment.duration_minutes) or 0)
        if coverage_end is None:
            coverage_start = paid_at
            segment_count = 1
        elif paid_at <= coverage_end + timedelta(minutes=grace_minutes):
            # Extension inside coverage (or its grace): same segment,
            # stacked after the current end when bought early.
            segment_count += 1
        else:
            coverage_start = paid_at
            segment_count = 1
        base = max(paid_at, coverage_end) if coverage_end is not None else paid_at
        coverage_end = base + duration
        grace_minutes = _valid_grace(payment.grace_minutes)
    grace_end = (
        coverage_end + timedelta(minutes=grace_minutes)
        if coverage_end is not None and grace_minutes else coverage_end
    )

    latest_candidates = timed + untimed_today
    latest = (
        max(latest_candidates, key=lambda payment: _aware(payment.paid_at))
        if latest_candidates else None
    )
    common = {
        "checked_at": now,
        "untimed_today_count": len(untimed_today),
        "latest_paid_at": _aware(latest.paid_at) if latest else None,
        "latest": latest,
        "payments": tuple(rows),
    }

    if coverage_end is not None and now <= coverage_end:
        return CheckResult(
            state=PAID, coverage_start=coverage_start,
            coverage_end=coverage_end, grace_end=grace_end,
            grace_minutes=grace_minutes, timed_count=segment_count, **common,
        )
    if coverage_end is not None and grace_minutes and now <= grace_end:
        return CheckResult(
            state=GRACE, coverage_start=coverage_start,
            coverage_end=coverage_end, grace_end=grace_end,
            grace_minutes=grace_minutes, timed_count=segment_count, **common,
        )
    # A newer untimed payment today means somebody paid again without
    # a duration: the end is unknown, not simply expired.
    last_timed_paid = _aware(timed[-1].paid_at) if timed else None
    if untimed_today and (
        last_timed_paid is None
        or _aware(untimed_today[-1].paid_at) > last_timed_paid
    ):
        return CheckResult(
            state=UNKNOWN, coverage_start=coverage_start,
            coverage_end=coverage_end, grace_end=grace_end,
            grace_minutes=grace_minutes,
            timed_count=segment_count if coverage_end is not None else 0,
            **common,
        )
    if coverage_end is not None and now - coverage_end <= EXPIRED_DISPLAY:
        return CheckResult(
            state=EXPIRED, coverage_start=coverage_start,
            coverage_end=coverage_end, grace_end=grace_end,
            grace_minutes=grace_minutes, timed_count=segment_count, **common,
        )
    if untimed_today:
        return CheckResult(state=UNKNOWN, **common)
    return CheckResult(state=NO_PAYMENT, **common)


async def check(
    session: AsyncSession, ctx: Ctx, *, context_type: str, value: str,
    location_id: str = "", now: datetime | None = None,
) -> CheckResult:
    """Scoped exact lookup. Caller validates location_id against scope.

    Organisation and the caller's location scope always apply; a
    chosen location only narrows further. Matching is exact after the
    same normalisation the kiosk and staff search use (``ABC 123``
    finds the plate stored as ``ABC123``; a partial value finds
    nothing). Only approved transactions count.
    """
    now = _aware(now or datetime.now(timezone.utc))
    candidates = kiosk_context.search_candidates(value)
    stmt = (
        select(Transaction, PaymentRequest, Kiosk, Location)
        .join(PaymentRequest, PaymentRequest.id == Transaction.payment_request_id)
        .join(Kiosk, Kiosk.id == PaymentRequest.kiosk_id)
        .join(Location, Location.id == Kiosk.location_id)
        .where(
            PaymentRequest.organisation_id == ctx.org_id,
            PaymentRequest.context_type == context_type,
            func.upper(PaymentRequest.context_value).in_(candidates),
            Transaction.status == "approved",
            Transaction.created_at >= now - TIMED_LOOKBACK,
            Transaction.created_at <= now,
        )
        .order_by(Transaction.created_at.desc(), Transaction.id.desc())
        .limit(MAX_ROWS)
    )
    if location_id:
        stmt = stmt.where(Kiosk.location_id == location_id)
    stmt = access.location_filter(ctx, stmt, Kiosk.location_id)
    payments = [
        CheckPayment(
            paid_at=transaction.created_at,
            duration_minutes=request_row.duration_minutes,
            grace_minutes=request_row.grace_minutes_snapshot or 0,
            amount_minor=transaction.amount_minor,
            currency=request_row.currency,
            description=request_row.description,
            location_name=location.name,
            kiosk_name=kiosk.name,
            reference=transaction.reference,
        )
        for transaction, request_row, kiosk, location
        in (await session.execute(stmt)).all()
    ]
    return evaluate(payments, now=now)


def vilnius_time(value: datetime | None) -> str:
    """``20 Dec 2026, 15:38`` in Europe/Vilnius, or an em dash."""
    if value is None:
        return "—"
    return _aware(value).astimezone(VILNIUS).strftime("%d %b %Y, %H:%M")


def vilnius_clock(value: datetime | None) -> str:
    # Time of day in Europe/Vilnius, e.g. 15:38, or an em dash.
    if value is None:
        return "—"
    return _aware(value).astimezone(VILNIUS).strftime("%H:%M")
