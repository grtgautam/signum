"""Organisation console. Every handler takes its organisation from `ctx`.

The organisation id comes from the signed session, never from the URL. The
optional `location` query parameter is a filter only: it is accepted when it is
inside the caller's scope and ignored otherwise.
"""

import csv
import hashlib
import io
import time
from datetime import datetime, time as clock_time, timedelta, timezone
from zoneinfo import ZoneInfo

import segno
from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse, Response
from sqlalchemy import and_, case, func, literal_column, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from .. import access
from ..access import Ctx, location_filter, scoped
from ..db import get_session
from ..deps import dashboard_ctx, get_session_data, require_user
from ..models import (
    AuditLog, Invitation, InvitationLocation, Kiosk, Location,
    Membership, MembershipLocation, PaymentRequest, SecurityEvent,
    SigningKey, Transaction, User,
)
from ..security import limits
from ..security import payload as payload_mod
from ..security import sessions
from ..services import (
    audit, events, kiosk_context, kiosks, orgs, plans, risk, screen, staff_check,
)
from ..services.payments import address_for
from ..settings import get_settings
from ..templating import templates

router = APIRouter(prefix="/app")
VILNIUS = ZoneInfo("Europe/Vilnius")


def _csrf(request: Request, token: str) -> None:
    # Check the CSRF token of a dashboard POST.
    data = sessions.load(request, get_settings().session_secret)
    sessions.require_csrf(data, token)


# Saved-flash banners: a redirect after a successful change carries only
# one of these fixed codes, never free text from the address, so a shared
# or edited link cannot put words on the page. Unknown codes show nothing.
SAVED_MESSAGES = {
    "location-added": "Saved: the location was added.",
    "location-deactivated": "Saved: the location was deactivated. Its history is kept.",
    "location-reactivated": "Saved: the location is active again.",
    "location-renamed": "Saved: the location name was changed.",
    "address-saved": "Saved: the location address was changed.",
    "kiosk-saved": "Saved: the kiosk settings were changed. An open kiosk screen picks them up when it returns to the price list; reload it if it does not.",
    "kiosk-picture-removed": "Saved: the screen picture was removed.",
    "kiosk-enabled": "Saved: the kiosk is resumed.",
    "kiosk-disabled": "Saved: the kiosk is paused and cannot issue codes until you resume it.",
    "kiosk-revoked": "Saved: the kiosk is disconnected permanently. This cannot be undone.",
    "org-renamed": "Saved: the organisation name was changed.",
    "logo-saved": "Saved: the organisation logo was changed.",
    "logo-removed": "Saved: the organisation logo was removed.",
    "org-reopened": "Saved: the organisation is open again.",
    "role-changed": "Saved: the member role was changed.",
    "member-deactivated": "Saved: the member was deactivated. Their history stays readable.",
}


def render(request: Request, template: str, ctx: Ctx, *, status_code: int = 200, **extra):
    # Render a dashboard page with the shared context.
    data = sessions.load(request, get_settings().session_secret)
    base = {
        "settings": get_settings(),
        "ctx": ctx,
        "csrf": data.csrf if data else "",
        "user": ctx.user,
        "today": datetime.now(timezone.utc),
        "now": datetime.now(timezone.utc),
        "saved_message": SAVED_MESSAGES.get(request.query_params.get("saved", "")),
    }
    base.update(extra)
    return templates.TemplateResponse(request, template, base, status_code=status_code)


async def _locations(session: AsyncSession, ctx: Ctx) -> list[Location]:
    # Locations the caller may see, sorted by name.
    stmt = scoped(ctx, select(Location), Location.organisation_id).order_by(Location.name)
    if not ctx.is_owner:
        stmt = stmt.where(Location.id.in_(sorted(ctx.location_ids) or [""]))
    return list((await session.execute(stmt)).scalars())


def _selected(ctx: Ctx, locations: list[Location], value: str) -> str:
    # Keep the filter only when the location is in the caller's scope.
    allowed = {location.id for location in locations}
    return value if value in allowed else ""


# ------------------------------------------------------------------ overview
@router.get("")
@router.get("/")
async def overview(
    request: Request, location: str = "", ctx: Ctx = Depends(dashboard_ctx),
    session: AsyncSession = Depends(get_session),
):
    """Dashboard home: today's totals, recent payments and kiosks marked for inspection."""
    page_started = time.perf_counter()
    start = access.today_start()
    locations = await _locations(session, ctx)
    selected = _selected(ctx, locations, location)

    # Today's gateway answers. The success rate is approved over approved plus
    # declined transactions: security events are refused scans and kiosk
    # sign-ins, not payment attempts, so they never enter that maths. The
    # amount is EUR only, because amounts in other currencies must not be
    # added up and labelled as euros.
    base = (
        select(
            func.count().filter(Transaction.status == "approved"),
            func.count().filter(Transaction.status == "declined"),
            func.coalesce(
                func.sum(
                    case(
                        (
                            (Transaction.status == "approved")
                            & (PaymentRequest.currency == "EUR"),
                            Transaction.amount_minor,
                        ),
                        else_=0,
                    )
                ),
                0,
            ),
        )
        .join(PaymentRequest, PaymentRequest.id == Transaction.payment_request_id)
        .join(Kiosk, Kiosk.id == PaymentRequest.kiosk_id)
        .where(
            PaymentRequest.organisation_id == ctx.org_id,
            Transaction.created_at >= start,
        )
    )
    if selected:
        base = base.where(Kiosk.location_id == selected)
    base = location_filter(ctx, base, Kiosk.location_id)
    paid_count, declined_count, paid_amount = (await session.execute(base)).one()

    refused_stmt = (
        select(func.count())
        .select_from(SecurityEvent)
        .where(SecurityEvent.organisation_id == ctx.org_id, SecurityEvent.created_at >= start)
    )
    if selected or not ctx.is_owner:
        refused_stmt = refused_stmt.join(
            Kiosk, Kiosk.id == SecurityEvent.kiosk_id_verified
        )
        if selected:
            refused_stmt = refused_stmt.where(Kiosk.location_id == selected)
        else:
            refused_stmt = refused_stmt.where(
                Kiosk.location_id.in_(sorted(ctx.location_ids) or [""])
            )
    refused = (await session.execute(refused_stmt)).scalar_one()

    kiosk_stmt = location_filter(
        ctx, scoped(ctx, select(Kiosk), Kiosk.organisation_id), Kiosk.location_id
    )
    if selected:
        kiosk_stmt = kiosk_stmt.where(Kiosk.location_id == selected)
    kiosk_rows = list((await session.execute(kiosk_stmt)).scalars())
    marks = await risk.marks(session, ctx.org_id)
    marked = [k for k in kiosk_rows if marks.get(k.id, {}).get("needs_inspection")]

    event_stmt = (
        select(SecurityEvent)
        .where(SecurityEvent.organisation_id == ctx.org_id)
        .order_by(SecurityEvent.created_at.desc())
        .limit(8)
    )
    if selected or not ctx.is_owner:
        event_stmt = event_stmt.join(Kiosk, Kiosk.id == SecurityEvent.kiosk_id_verified)
        if selected:
            event_stmt = event_stmt.where(Kiosk.location_id == selected)
        else:
            event_stmt = event_stmt.where(
                Kiosk.location_id.in_(sorted(ctx.location_ids) or [""])
            )
    recent = list((await session.execute(event_stmt)).scalars())

    payment_stmt = (
        select(Transaction, PaymentRequest, Kiosk)
        .join(PaymentRequest, PaymentRequest.id == Transaction.payment_request_id)
        .join(Kiosk, Kiosk.id == PaymentRequest.kiosk_id)
        .where(PaymentRequest.organisation_id == ctx.org_id, Transaction.created_at >= start)
        .order_by(Transaction.created_at.desc())
        .limit(6)
    )
    if selected:
        payment_stmt = payment_stmt.where(Kiosk.location_id == selected)
    payment_stmt = location_filter(ctx, payment_stmt, Kiosk.location_id)
    payments = (await session.execute(payment_stmt)).all()

    kiosk_names = {k.id: k.name for k in kiosk_rows}
    ids = {e.kiosk_id_verified for e in recent if e.kiosk_id_verified}
    if ids:
        rows = (await session.execute(select(Kiosk).where(Kiosk.id.in_(ids)))).scalars()
        kiosk_names.update({k.id: k.name for k in rows})

    # 30-day approved payment count, one point per day, drawn as inline SVG.
    first_day = (datetime.now(timezone.utc) - timedelta(days=29)).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    day = func.date_trunc(literal_column("'day'"), Transaction.created_at).label("day")
    spark_stmt = (
        select(day, func.count())
        .join(PaymentRequest, PaymentRequest.id == Transaction.payment_request_id)
        .join(Kiosk, Kiosk.id == PaymentRequest.kiosk_id)
        .where(
            PaymentRequest.organisation_id == ctx.org_id,
            Transaction.status == "approved",
            Transaction.created_at >= first_day,
        )
        .group_by(day)
    )
    if selected:
        spark_stmt = spark_stmt.where(Kiosk.location_id == selected)
    spark_stmt = location_filter(ctx, spark_stmt, Kiosk.location_id)
    by_day = {
        row[0].date(): row[1] for row in (await session.execute(spark_stmt)).all()
    }
    counts = [
        by_day.get((first_day + timedelta(days=index)).date(), 0) for index in range(30)
    ]
    peak = max(counts) or 1
    spark = [
        {
            "x": round(index * 280 / 29, 1),
            "y": round(44 - (value / peak) * 40, 1),
            "v": value,
        }
        for index, value in enumerate(counts)
    ]
    spark_line = " ".join(f"{point['x']},{point['y']}" for point in spark)
    spark_total = sum(counts)

    # Exact values for the small technical line under each card.
    key_row = (
        await session.get(SigningKey, ctx.organisation.signing_key_id)
        if ctx.organisation.signing_key_id else None
    )
    key_id, fingerprint = "", ""
    if key_row is not None:
        key_id = key_row.key_id
        digest = hashlib.sha256(key_row.public_key).hexdigest()
        fingerprint = "-".join(digest[index:index + 4] for index in range(0, 16, 4)).upper()

    last_stmt = (
        scoped(ctx, select(PaymentRequest), PaymentRequest.organisation_id)
        .join(Kiosk, Kiosk.id == PaymentRequest.kiosk_id)
        .order_by(PaymentRequest.issued_at.desc())
        .limit(1)
    )
    last_stmt = location_filter(ctx, last_stmt, Kiosk.location_id)
    last_request = (await session.execute(last_stmt)).scalar_one_or_none()
    qr_version = qr_bytes = None
    if last_request is not None and last_request.signature:
        address = address_for(
            get_settings().app_base_url,
            payload_mod.build(
                org_id=last_request.organisation_id, kiosk_id=last_request.kiosk_id,
                amount_minor=last_request.amount_minor, currency=last_request.currency,
                iat=int(last_request.issued_at.timestamp()),
                exp=int(last_request.expires_at.timestamp()),
                nonce=last_request.nonce, key_id=last_request.key_id,
            ),
            last_request.signature,
        )
        qr_bytes = len(address.encode())
        qr_version = segno.make(address, error="m").version

    tech = {
        "key_id": key_id,
        "fingerprint": fingerprint,
        "ttl": get_settings().qr_ttl_seconds,
        "qr_version": qr_version,
        "qr_bytes": qr_bytes,
        "latency_ms": round((time.perf_counter() - page_started) * 1000, 1),
    }

    # Getting started, in the caller's scope but ignoring the location
    # filter: an established shop filtering to an empty location is not a new
    # shop. The checklist shows until there is a kiosk and a first approved
    # (simulated) payment.
    kiosk_count_stmt = location_filter(
        ctx,
        select(func.count()).select_from(Kiosk).where(
            Kiosk.organisation_id == ctx.org_id
        ),
        Kiosk.location_id,
    )
    has_kiosk = (await session.execute(kiosk_count_stmt)).scalar_one() > 0
    paid_ever_stmt = (
        select(func.count())
        .select_from(Transaction)
        .join(PaymentRequest, PaymentRequest.id == Transaction.payment_request_id)
        .join(Kiosk, Kiosk.id == PaymentRequest.kiosk_id)
        .where(
            PaymentRequest.organisation_id == ctx.org_id,
            Transaction.status == "approved",
        )
    )
    paid_ever_stmt = location_filter(ctx, paid_ever_stmt, Kiosk.location_id)
    has_paid_payment = (await session.execute(paid_ever_stmt)).scalar_one() > 0

    # Checklist v2 facts: a location, a connected kiosk (the platform
    # has seen it connect), and whether a second person can get in. The
    # invite step is a recommendation inside the checklist, not a reason
    # to keep showing it to an established single-owner shop.
    connected_stmt = location_filter(
        ctx,
        select(func.count()).select_from(Kiosk).where(
            Kiosk.organisation_id == ctx.org_id,
            Kiosk.last_seen_at.is_not(None),
        ),
        Kiosk.location_id,
    )
    kiosk_connected = (await session.execute(connected_stmt)).scalar_one() > 0
    member_counts = dict(
        (
            await session.execute(
                select(Membership.role, func.count()).where(
                    Membership.organisation_id == ctx.org_id,
                    Membership.deactivated_at.is_(None),
                ).group_by(Membership.role)
            )
        ).all()
    )
    pending_stmt = select(func.count()).select_from(Invitation).where(
        Invitation.organisation_id == ctx.org_id,
        Invitation.used_at.is_(None),
        Invitation.expires_at > datetime.now(timezone.utc),
    )
    pending_invites = (await session.execute(pending_stmt)).scalar_one()

    now = datetime.now(timezone.utc)
    return render(
        request, "dash/overview.html", ctx,
        paid_count=paid_count, declined_count=declined_count,
        paid_amount=paid_amount, refused=refused,
        kiosks=kiosk_rows, now=now,
        health=kiosks.health_counts(kiosk_rows, marked, now),
        marked=marked, recent=recent, kiosk_names=kiosk_names,
        payments=payments, labels=events.LABELS, plain=events.PLAIN,
        locations=locations, selected=selected,
        spark=spark, spark_line=spark_line, spark_total=spark_total, tech=tech,
        has_kiosk=has_kiosk, has_paid_payment=has_paid_payment,
        has_location=bool(locations), kiosk_connected=kiosk_connected,
        member_count=sum(member_counts.values()),
        owner_count=member_counts.get("owner", 0),
        pending_invites=pending_invites,
        show_onboarding=not (has_kiosk and has_paid_payment),
        can_manage_kiosks=ctx.role in {"owner", "manager"},
        first_location_id=locations[0].id if locations else None,
    )


# ------------------------------------------------------------------ transactions
# The list shows the newest TRANSACTION_PAGE_SIZE rows, but every total on
# the page is aggregated over the whole filtered set, per currency: amounts
# in different currencies are never added together and labelled as one.
TRANSACTION_PAGE_SIZE = 200
PERIOD_LABELS = {
    "all": "All time",
    "today": "Today",
    "yesterday": "Yesterday",
    "7d": "Last 7 days",
}


def _clean_query(q: str) -> str:
    # Trim the search text and cap its length.
    # NUL cannot go into a Postgres text comparison; drop it, do not 500.
    return (q or "").replace("\x00", "").strip()[:64]


def _clean_status(status: str) -> str:
    # Only approved or declined are valid status filters.
    return status if status in {"approved", "declined"} else ""


def _period_window(period: str) -> tuple[str, datetime | None, datetime | None]:
    """A named Vilnius-day window as UTC bounds. Unknown names mean all time.

    The bounds are Vilnius midnights, the same day the page shows times in,
    so "today" here matches the times in the table. "Last 7 days" is today
    and the six days before it.
    """
    period = period if period in PERIOD_LABELS else "all"
    if period == "all":
        return period, None, None
    today = datetime.now(VILNIUS).date()
    if period == "today":
        first_day, last_day = today, today + timedelta(days=1)
    elif period == "yesterday":
        first_day, last_day = today - timedelta(days=1), today
    else:  # 7d
        first_day, last_day = today - timedelta(days=6), today + timedelta(days=1)
    first = datetime.combine(first_day, clock_time.min, tzinfo=VILNIUS).astimezone(timezone.utc)
    last = datetime.combine(last_day, clock_time.min, tzinfo=VILNIUS).astimezone(timezone.utc)
    return period, first, last


async def _transaction_kiosks(
    session: AsyncSession, ctx: Ctx, selected_location: str
) -> list[Kiosk]:
    """Kiosks the caller may filter by: their scope, narrowed to the location."""
    stmt = location_filter(
        ctx, scoped(ctx, select(Kiosk), Kiosk.organisation_id), Kiosk.location_id
    )
    if selected_location:
        stmt = stmt.where(Kiosk.location_id == selected_location)
    return list((await session.execute(stmt.order_by(Kiosk.name))).scalars())


def _selected_kiosk(kiosks: list[Kiosk], value: str) -> str:
    """A kiosk filter is accepted only inside the caller's scope, like location."""
    return value if value in {kiosk.id for kiosk in kiosks} else ""


def _transaction_stmt(*columns):
    # Base query joining transactions, payment requests and kiosks.
    return (
        select(*columns)
        .select_from(Transaction)
        .join(PaymentRequest, PaymentRequest.id == Transaction.payment_request_id)
        .join(Kiosk, Kiosk.id == PaymentRequest.kiosk_id)
    )


SEARCH_CONTEXT_TYPES = {"parking_plate", "order_number", "table", "custom"}


def _clean_context_type(value: str) -> str:
    # Keep the context type only when it is one of the known types.
    return value if value in SEARCH_CONTEXT_TYPES else ""


def _apply_transaction_filters(
    stmt, ctx: Ctx, *, status: str = "", selected_location: str = "",
    selected_kiosk: str = "", window: tuple = (None, None), query: str = "",
    context_type: str = "",
):
    """The one filter set behind the list, the totals, duplicates and the CSV.

    Organisation and location scope always apply. The search matches exactly,
    after normalisation, on what the payment was for (plate, order, table,
    custom) or on either reference the customer can quote: the payment
    reference and the gateway reference shown on the receipt. A partial
    plate, a "%"/"_" wildcard or a word from the description matches
    nothing, so this cannot be used to browse plates. There is no public
    equivalent of this lookup.
    """
    stmt = stmt.where(PaymentRequest.organisation_id == ctx.org_id)
    if status:
        stmt = stmt.where(Transaction.status == status)
    if selected_location:
        stmt = stmt.where(Kiosk.location_id == selected_location)
    if selected_kiosk:
        stmt = stmt.where(PaymentRequest.kiosk_id == selected_kiosk)
    first, last = window
    if first is not None:
        stmt = stmt.where(Transaction.created_at >= first)
    if last is not None:
        stmt = stmt.where(Transaction.created_at < last)
    if query:
        candidates = kiosk_context.search_candidates(query)
        context_match = func.upper(PaymentRequest.context_value).in_(candidates)
        if context_type:
            # Type-scoped search: a plate value must not match an
            # order, table or custom value that happens to be equal,
            # and references are not searched under a type scope.
            stmt = stmt.where(
                PaymentRequest.context_type == context_type, context_match
            )
        else:
            stmt = stmt.where(
                or_(
                    context_match,
                    func.upper(PaymentRequest.ref) == query.upper(),
                    func.upper(Transaction.reference) == query.upper(),
                )
            )
    return location_filter(ctx, stmt, Kiosk.location_id)


async def _duplicate_warnings(
    session: AsyncSession, ctx: Ctx, *, selected_location: str,
    selected_kiosk: str, contexts: list | None,
) -> list[dict]:
    """Possible double payments today: same context, same amount, approved.

    Grouped per location: the same plate or order paid at two locations
    today is two real payments, not a duplicate. The window is always
    today, whatever period the list is showing, and the
    location/kiosk scope always applies. ``contexts`` is None when there is
    no search (warn about every duplicate today) or the contexts the search
    matched, so searching one gateway reference still warns about the other
    payment for the same plate. Different amounts, different currencies,
    declined answers and yesterday's payments never warn.
    """
    if contexts is not None and not contexts:
        return []
    _, first, last = _period_window("today")
    scope = {
        "status": "approved",
        "selected_location": selected_location,
        "selected_kiosk": selected_kiosk,
        "window": (first, last),
    }
    upper_value = func.upper(PaymentRequest.context_value)
    stmt = _transaction_stmt(
        Kiosk.location_id,
        PaymentRequest.context_type,
        upper_value.label("value_key"),
        func.max(PaymentRequest.context_value),
        func.max(PaymentRequest.context_label),
        Transaction.amount_minor,
        PaymentRequest.currency,
        func.count(),
    ).where(
        PaymentRequest.context_type.is_not(None),
        PaymentRequest.context_value.is_not(None),
    )
    stmt = _apply_transaction_filters(stmt, ctx, **scope)
    if contexts is not None:
        stmt = stmt.where(
            or_(
                *(
                    and_(
                        PaymentRequest.context_type == context_type,
                        upper_value == value_key,
                    )
                    for context_type, value_key in contexts
                )
            )
        )
    stmt = (
        stmt.group_by(
            Kiosk.location_id, PaymentRequest.context_type, upper_value,
            Transaction.amount_minor, PaymentRequest.currency,
        )
        .having(func.count() >= 2)
        .order_by(func.count().desc(), Transaction.amount_minor)
        .limit(5)
    )
    location_names = {
        row.id: row.name
        for row in (
            await session.execute(
                select(Location).where(
                    Location.organisation_id == ctx.org_id
                )
            )
        ).scalars()
    }
    warnings = []
    for (location_id, context_type, value_key, value, label, amount,
         currency, count) in (await session.execute(stmt)).all():
        time_stmt = _transaction_stmt(Transaction.created_at).where(
            Kiosk.location_id == location_id,
            PaymentRequest.context_type == context_type,
            upper_value == value_key,
            Transaction.amount_minor == amount,
            PaymentRequest.currency == currency,
        )
        time_stmt = _apply_transaction_filters(time_stmt, ctx, **scope)
        times = list(
            (
                await session.execute(
                    time_stmt.order_by(Transaction.created_at).limit(6)
                )
            ).scalars()
        )
        shown_label = label or kiosk_context.DEFAULT_LABELS.get(context_type, context_type)
        warnings.append({
            "display": (
                f"{shown_label}: "
                f"{kiosk_context.display_value(context_type, value)}"
            ),
            "amount_minor": amount,
            "currency": currency,
            "count": count,
            "location_name": location_names.get(location_id, "One location"),
            "times": times,
            "more": max(0, count - len(times)),
        })
    return warnings


async def _transactions_page(
    request: Request, ctx: Ctx, session: AsyncSession, *, status: str,
    location: str, kiosk: str, period: str, query: str,
    context_type: str = "",
):
    # Shared payments list: filters, totals, duplicates and the page render.
    locations = await _locations(session, ctx)
    selected = _selected(ctx, locations, location)
    kiosks = await _transaction_kiosks(session, ctx, selected)
    selected_kiosk = _selected_kiosk(kiosks, kiosk)
    status = _clean_status(status)
    period, first, last = _period_window(period)
    context_type = _clean_context_type(context_type)
    filters = {
        "status": status,
        "selected_location": selected,
        "selected_kiosk": selected_kiosk,
        "window": (first, last),
        "query": query,
        "context_type": context_type,
    }

    rows_stmt = _apply_transaction_filters(
        _transaction_stmt(Transaction, PaymentRequest, Kiosk), ctx, **filters
    )
    rows = (
        await session.execute(
            rows_stmt.order_by(
                Transaction.created_at.desc(), Transaction.id.desc()
            ).limit(TRANSACTION_PAGE_SIZE)
        )
    ).all()

    # True totals over the full filtered set, not over the page above.
    totals_stmt = _apply_transaction_filters(
        _transaction_stmt(
            func.count(),
            func.count().filter(Transaction.status == "approved"),
            func.count().filter(Transaction.status == "declined"),
        ),
        ctx, **filters,
    )
    total_count, approved_count, declined_count = (
        await session.execute(totals_stmt)
    ).one()

    # A plain transaction search is a read, not an admin change. It must
    # not write an Audit log entry; exports stay audited and labelled.
    currency_stmt = _apply_transaction_filters(
        _transaction_stmt(
            PaymentRequest.currency, func.count(),
            func.coalesce(func.sum(Transaction.amount_minor), 0),
        ).where(Transaction.status == "approved"),
        ctx, **filters,
    )
    approved_totals = [
        {"currency": currency, "count": count, "total_minor": int(total)}
        for currency, count, total in (
            await session.execute(
                currency_stmt.group_by(PaymentRequest.currency).order_by(
                    PaymentRequest.currency
                )
            )
        ).all()
    ]

    # A search narrows the duplicate warning to the contexts it matched,
    # including a match by reference; no search warns about today as a whole.
    contexts = None
    if query:
        context_stmt = _apply_transaction_filters(
            _transaction_stmt(
                PaymentRequest.context_type,
                func.upper(PaymentRequest.context_value),
            ).where(PaymentRequest.context_value.is_not(None)).distinct(),
            ctx, **filters,
        )
        contexts = [
            (context_type, value_key)
            for context_type, value_key in (
                await session.execute(context_stmt.limit(20))
            ).all()
            if context_type
        ]
    duplicate_warnings = await _duplicate_warnings(
        session, ctx, selected_location=selected,
        selected_kiosk=selected_kiosk, contexts=contexts,
    )

    location_names = {row.id: row.name for row in locations}
    kiosk_names = {row.id: row.name for row in kiosks}
    active_filters = []
    if period != "all":
        active_filters.append(PERIOD_LABELS[period])
    if status:
        active_filters.append(status.capitalize())
    if selected:
        active_filters.append(location_names.get(selected, "One location"))
    if selected_kiosk:
        active_filters.append(kiosk_names.get(selected_kiosk, "One kiosk"))
    if query:
        # Never repeat the searched plate in the summary line.
        active_filters.append(
            f"exact search ({context_type})" if context_type else "exact search"
        )

    today = datetime.now(VILNIUS).date()
    today_ids = {
        transaction.id
        for transaction, _request, _kiosk in rows
        if transaction.created_at.astimezone(VILNIUS).date() == today
    }
    return render(
        request, "dash/transactions.html", ctx, rows=rows, status=status,
        q=query, period=period, locations=locations, selected=selected,
        kiosks=kiosks, selected_kiosk=selected_kiosk,
        location_names=location_names, active_filters=active_filters,
        export_start=(today - timedelta(days=29)).isoformat(),
        export_end=today.isoformat(), export_max_rows=MAX_EXPORT_ROWS,
        total_count=total_count, approved_count=approved_count,
        declined_count=declined_count, approved_totals=approved_totals,
        duplicate_warnings=duplicate_warnings, today_ids=today_ids,
        context_type=context_type,
    )


@router.get("/transactions")
async def transactions(
    # Payments list, filtered by the query string (period, status, kiosk, search).
    request: Request, status: str = "", location: str = "", kiosk: str = "",
    period: str = "all", ctx: Ctx = Depends(dashboard_ctx),
    session: AsyncSession = Depends(get_session),
):
    # There is deliberately no q parameter here: a plate in a GET address
    # would land in the URL, the browser history and the access log, so a
    # q in the address is ignored and the search box stays empty. The
    # other filters name no customer, so they may travel in the address.
    return await _transactions_page(
        request, ctx, session, status=status, location=location,
        kiosk=kiosk, period=period, query="",
    )


@router.post("/transactions")
async def transactions_search(
    # The search form posts here, then redirects to the GET URL above.
    # Demo accounts are allowed to search; other POSTs in the demo are blocked.
    request: Request, status: str = Form(""), location: str = Form(""),
    kiosk: str = Form(""), period: str = Form("all"), q: str = Form(""),
    context_type: str = Form(""),
    csrf: str = Form(""), ctx: Ctx = Depends(dashboard_ctx),
    session: AsyncSession = Depends(get_session),
):
    """Staff search by POST so a plate never lands in the URL or access log.

    Exact-value searches are rate limited per account, so plate guessing
    is slow. A search is a read only: it writes no Audit log entry.
    """
    _csrf(request, csrf)
    query = _clean_query(q)
    if query and not limits.allow("staff_search", f"{ctx.org_id}:{ctx.user.id}"):
        raise HTTPException(status_code=429, detail="Too many searches. Try again later.")
    return await _transactions_page(
        request, ctx, session, status=status, location=location,
        kiosk=kiosk, period=period, query=query,
        context_type=_clean_context_type(context_type),
    )


# ------------------------------------------------------------------ staff check
CHECK_CONTEXT_LABELS = {
    "parking_plate": "Vehicle plate",
    "order_number": "Order number",
    "table": "Table number",
    "custom": "Custom label",
}


def _check_page(request, ctx, *, locations, selected_location="",
                options=None, context_type="", value="", result=None,
                error=None, status_code=200):
    """Render the staff check page. ``locations`` is named apart so the
    layout location switcher does not fight the check form's own
    location select."""
    context_options = options or []
    if not context_type and context_options:
        context_type = context_options[0]["value"]
    if not context_type:
        context_type = "parking_plate"
    context_label = staff_check.label_from_options(context_options, context_type)
    choice = staff_check.context_choice(context_type, context_label)
    context_labels = {
        option["value"]: option["label"] for option in context_options
    }
    context_labels.setdefault(context_type, choice["label"])
    display_value = ""
    if result is not None and value:
        display_value = kiosk_context.display_value(
            context_type,
            kiosk_context.search_candidates(value)[-1]
            if context_type == "parking_plate" else value.strip(),
        )
    return render(
        request, "dash/check.html", ctx, status_code=status_code,
        check_locations=locations, selected_location=selected_location,
        context_options=context_options, context_type=context_type,
        context_label=choice["label"], context_placeholder=choice["placeholder"],
        context_help=choice["help"], context_example=choice["example"],
        context_inputmode=choice["inputmode"], context_labels=context_labels,
        value=value, display_value=display_value, result=result, error=error,
        vilnius_time=staff_check.vilnius_time,
        vilnius_clock=staff_check.vilnius_clock,
    )


async def _check_location(session, ctx, location_id: str):
    """Scoped locations plus the validated choice.

    A supplied location outside the caller's scope (another
    organisation's, or one a manager/viewer is not assigned to) is a
    404, never silently widened to every location: staff who picked
    one car park must not be shown another one's payments.
    """
    locations = await _locations(session, ctx)
    selected = (location_id or "").strip()
    if selected and selected not in {location.id for location in locations}:
        raise access.not_found()
    return locations, selected


@router.get("/check")
async def staff_check_form(
    # Staff check page inside the dashboard (same service as /staff-check).
    request: Request, location_id: str = "", location: str = "",
    context_type: str = "",
    ctx: Ctx = Depends(dashboard_ctx),
    session: AsyncSession = Depends(get_session),
):
    """Staff check form. Every role may use it, inside its own scope.

    The value itself is never taken from the address: it is posted,
    so a plate does not land in the URL, history or access log.
    """
    locations, selected = await _check_location(
        session, ctx, location_id or location
    )
    options = await staff_check.context_options(session, ctx, include_all=True)
    allowed = {option["value"] for option in options}
    kind = _clean_context_type(context_type)
    if kind not in allowed:
        kind = options[0]["value"]
    return _check_page(
        request, ctx, locations=locations, selected_location=selected,
        options=options, context_type=kind,
    )


@router.post("/check")
async def staff_check_search(
    # Exact staff check from inside the dashboard. The audited row never
    # contains the plate or order value.
    request: Request, context_type: str = Form("parking_plate"),
    value: str = Form(""), location_id: str = Form(""),
    csrf: str = Form(""), ctx: Ctx = Depends(dashboard_ctx),
    session: AsyncSession = Depends(get_session),
):
    """Exact staff check by POST: CSRF, rate limited, audited.

    The audit row carries the state, type and result count, never the
    plate/order value that was checked. Demo contexts may use it: it
    is a read-only search, allowlisted in access.py.
    """
    _csrf(request, csrf)
    locations, selected = await _check_location(session, ctx, location_id)
    options = await staff_check.context_options(session, ctx, include_all=True)
    kind = _clean_context_type(context_type)
    query = _clean_query(value)
    if not limits.allow("staff_check", f"{ctx.org_id}:{ctx.user.id}"):
        raise HTTPException(
            status_code=429, detail="Too many checks. Try again later."
        )
    if not kind:
        return _check_page(
            request, ctx, locations=locations, selected_location=selected,
            options=options, context_type=options[0]["value"], value=query,
            error="Choose what you are checking from the list.",
            status_code=400,
        )
    label = staff_check.label_from_options(options, kind)
    try:
        snapshot = kiosk_context.validate_value(kind, label, query)
    except kiosk_context.ContextError as exc:
        return _check_page(
            request, ctx, locations=locations, selected_location=selected,
            options=options, context_type=kind, value=query, error=str(exc),
            status_code=400,
        )
    result = await staff_check.check(
        session, ctx, context_type=kind,
        value=snapshot.context_value if snapshot else query,
        location_id=selected,
    )
    await audit.write(
        session, organisation_id=ctx.org_id, actor_user_id=ctx.user.id,
        action="check.searched",
        target=(
            f"exact check: state={result.state}, type={kind}, "
            f"results={len(result.payments)}, "
            f"scope={'one location' if selected else 'all my locations'}"
        ),
    )
    await session.commit()
    return _check_page(
        request, ctx, locations=locations, selected_location=selected,
        options=options, context_type=kind, value=query, result=result,
    )


# ------------------------------------------------------------------ CSV export
MAX_EXPORT_DAYS = 366
MAX_EXPORT_ROWS = 5000


def _export_days(start: str, end: str) -> tuple[datetime, datetime, str]:
    """Two Vilnius midnights and the file suffix. Raises ValueError on bad input."""
    today = datetime.now(VILNIUS).date()
    end_day = today if not end else datetime.strptime(end, "%Y-%m-%d").date()
    start_day = end_day - timedelta(days=29) if not start else datetime.strptime(start, "%Y-%m-%d").date()
    if start_day > end_day:
        raise ValueError("The first date must be before the second one.")
    if (end_day - start_day).days + 1 > MAX_EXPORT_DAYS:
        raise ValueError("Choose a range of one year or less.")
    first = datetime.combine(start_day, clock_time.min, tzinfo=VILNIUS).astimezone(timezone.utc)
    last = datetime.combine(end_day + timedelta(days=1), clock_time.min, tzinfo=VILNIUS).astimezone(timezone.utc)
    return first, last, f"{start_day.isoformat()}_{end_day.isoformat()}"


def _csv_safe(text: str) -> str:
    """Keep a staff-typed label from becoming a spreadsheet formula.

    Spreadsheets skip leading spaces and control characters before deciding
    a cell is a formula, so the check must skip them too ("  =SUM(A1)").
    """
    stripped = text.lstrip(" \t\r\n\x0b\x0c")
    return "'" + text if stripped[:1] in ("=", "+", "-", "@", "\t", "\r") else text


def _slug(text: str) -> str:
    # Safe short file-name part from an organisation name.
    cleaned = "".join(ch.lower() if ch.isalnum() else "-" for ch in text)
    return "-".join(part for part in cleaned.split("-") if part)[:40] or "shop"


async def _export_transactions(
    request: Request, ctx: Ctx, session: AsyncSession, *, start: str,
    end: str, location: str, status: str, kiosk: str, period: str,
    query: str, context_type: str = "",
):
    """One CSV row per transaction matching the page filters. Owner only.

    The date range and a named period both apply (the file holds their
    overlap), as do status, location, kiosk and the exact search. The
    search only ever arrives by POST, so a plate stays out of the address.
    At most MAX_EXPORT_ROWS rows, oldest first; one extra row is fetched so
    a truncated export is known, flagged in a header and in the audit log
    instead of passing as complete. Every export is audited, and the audit
    target says only that a search was used, never what was searched.
    """
    access.require(ctx, "owner")
    access.require_not_demo(ctx)
    context_type = _clean_context_type(context_type)
    if query and not limits.allow("staff_search", f"{ctx.org_id}:{ctx.user.id}"):
        raise HTTPException(status_code=429, detail="Too many searches. Try again later.")
    try:
        first, last, suffix = _export_days(start, end)
    except ValueError as exc:
        return templates.TemplateResponse(
            request, "errors/400.html",
            {"message": f"{exc} Use the form on the transactions page."}, status_code=400,
        )
    period, period_first, period_last = _period_window(period)
    if period_first is not None:
        first, last = max(first, period_first), min(last, period_last)

    locations = await _locations(session, ctx)
    selected = _selected(ctx, locations, location)
    kiosks = await _transaction_kiosks(session, ctx, selected)
    selected_kiosk = _selected_kiosk(kiosks, kiosk)
    status = _clean_status(status)
    stmt = _apply_transaction_filters(
        _transaction_stmt(Transaction, PaymentRequest, Kiosk), ctx,
        status=status, selected_location=selected,
        selected_kiosk=selected_kiosk, window=(first, last), query=query,
        context_type=context_type,
    )
    rows = (
        await session.execute(
            stmt.order_by(Transaction.created_at, Transaction.id).limit(
                MAX_EXPORT_ROWS + 1
            )
        )
    ).all()
    truncated = len(rows) > MAX_EXPORT_ROWS
    rows = rows[:MAX_EXPORT_ROWS]
    names = {location.id: location.name for location in locations}

    buffer = io.StringIO()
    writer = csv.writer(buffer, quoting=csv.QUOTE_MINIMAL, lineterminator="\r\n")
    writer.writerow(
        ["created_at", "amount", "currency", "status", "location", "kiosk",
         "request_id", "context_type", "context_label", "context_value",
         "context_display", "payment_ref", "gateway_reference"]
    )
    for transaction, request_row, kiosk_row in rows:
        writer.writerow([
            _csv_safe(
                transaction.created_at.astimezone(VILNIUS).isoformat(sep=" ", timespec="seconds")
            ),
            f"{transaction.amount_minor // 100}.{transaction.amount_minor % 100:02d}",
            _csv_safe(request_row.currency),
            _csv_safe(transaction.status),
            _csv_safe(names.get(kiosk_row.location_id, kiosk_row.location_id)),
            _csv_safe(kiosk_row.name),
            _csv_safe(request_row.id),
            # Owner-only export. The value is the stored compact form
            # (ABC123, 0042) for matching; the display form is grouped.
            _csv_safe(request_row.context_type or ""),
            _csv_safe(request_row.context_label or ""),
            _csv_safe(request_row.context_value or ""),
            _csv_safe(kiosk_context.row_display(request_row) or ""),
            # Both references a customer can quote, so the file can be
            # matched against a receipt without opening the console.
            _csv_safe(request_row.ref),
            _csv_safe(transaction.reference),
        ])

    filtered = bool(status or selected or selected_kiosk or query or period != "all")
    await audit.write(
        session, organisation_id=ctx.org_id, actor_user_id=ctx.user.id,
        action="transactions.exported",
        target=(
            f"{suffix}: {len(rows)} rows"
            + (f", truncated at {MAX_EXPORT_ROWS}" if truncated else "")
            + (", filtered" if filtered else "")
            + (f", type={context_type}" if query and context_type else "")
        )[:120],
    )
    await session.commit()

    filename = f"signum-{_slug(ctx.organisation.name)}-{suffix}.csv"
    return Response(
        content=buffer.getvalue().encode("utf-8"),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "X-Signum-Export-Rows": str(len(rows)),
            "X-Signum-Export-Truncated": "true" if truncated else "false",
        },
    )


@router.get("/transactions/export", include_in_schema=False)
async def export_transactions_get():
    """CSV export is POST-only; a GET is refused, never a download."""
    raise HTTPException(status_code=405, detail="Use the export form.")


@router.post("/transactions/export")
async def export_transactions_filtered(
    # CSV export of the filtered payments. POST only, so filters stay out of
    # the URL and the action is audited. Demo accounts cannot export.
    request: Request, start: str = Form(""), end: str = Form(""),
    location: str = Form(""), status: str = Form(""), kiosk: str = Form(""),
    period: str = Form("all"), q: str = Form(""), context_type: str = Form(""),
    csrf: str = Form(""),
    ctx: Ctx = Depends(dashboard_ctx), session: AsyncSession = Depends(get_session),
):
    """CSV export is POST-only with CSRF: no GET download link can be
    triggered cross-site or land in history/logs, and an active
    plate search matches the file without entering an address."""
    _csrf(request, csrf)
    return await _export_transactions(
        request, ctx, session, start=start, end=end, location=location,
        status=status, kiosk=kiosk, period=period, query=_clean_query(q),
        context_type=_clean_context_type(context_type),
    )


@router.get("/transactions/{request_id}")
async def transaction_detail(
    # One payment with its signed fields, status and transaction row.
    # Also fetched by ui.js to show the transaction drawer.
    request: Request, request_id: str, ctx: Ctx = Depends(dashboard_ctx),
    session: AsyncSession = Depends(get_session),
):
    request_row = await access.get_request(session, ctx, request_id)
    transaction = (
        await session.execute(
            select(Transaction).where(Transaction.payment_request_id == request_id)
        )
    ).scalar_one_or_none()
    kiosk = await session.get(Kiosk, request_row.kiosk_id)
    location = await session.get(Location, kiosk.location_id) if kiosk else None

    # The life of this one code, from the times recorded on its own rows:
    # issued on the kiosk, scanned on the customer's phone, then the
    # simulated gateway answer. A step that never happened says so instead
    # of borrowing a time from somewhere else.
    timeline = [{
        "label": "Code issued",
        "at": request_row.issued_at,
        "note": f"Payment reference {request_row.ref}",
        "state": "done",
    }]
    if request_row.scanned_at is not None:
        timeline.append({
            "label": "Scanned on the customer's phone",
            "at": request_row.scanned_at,
            "note": "",
            "state": "done",
        })
    else:
        timeline.append({
            "label": "Scanned on the customer's phone",
            "at": None,
            "note": "No scan recorded.",
            "state": "missing",
        })
    if transaction is not None:
        timeline.append({
            "label": (
                "Approved" if transaction.status == "approved"
                else "Declined"
            ),
            "at": transaction.created_at,
            "note": f"Gateway reference {transaction.reference}",
            "state": "ok" if transaction.status == "approved" else "danger",
        })
    elif request_row.status in {"paid", "declined"}:
        timeline.append({
            "label": (
                "Approved" if request_row.status == "paid"
                else "Declined"
            ),
            "at": None,
            "note": "No gateway answer recorded.",
            "state": "ok" if request_row.status == "paid" else "danger",
        })
    elif request_row.status == "expired":
        timeline.append({
            "label": "Expired",
            "at": request_row.expires_at,
            "note": "No payment was taken.",
            "state": "missing",
        })
    else:
        timeline.append({
            "label": "Waiting for payment",
            "at": request_row.expires_at,
            "note": "The code stops working at this time.",
            "state": "missing",
        })

    # Other payments for the same plate, order, table or custom value, in
    # the caller's scope only: another organisation's payment for the same
    # plate, and a payment at a location this person cannot see, stay out.
    other_rows = []
    other_count = 0
    if request_row.context_type and request_row.context_value:
        other_filters = (
            PaymentRequest.organisation_id == ctx.org_id,
            PaymentRequest.context_type == request_row.context_type,
            func.upper(PaymentRequest.context_value)
            == request_row.context_value.upper(),
            PaymentRequest.id != request_row.id,
        )
        count_stmt = location_filter(
            ctx,
            _transaction_stmt(func.count()).where(*other_filters),
            Kiosk.location_id,
        )
        other_count = (await session.execute(count_stmt)).scalar_one()
        rows_stmt = location_filter(
            ctx,
            _transaction_stmt(Transaction, PaymentRequest, Kiosk).where(
                *other_filters
            ),
            Kiosk.location_id,
        )
        other_rows = (
            await session.execute(
                rows_stmt.order_by(
                    Transaction.created_at.desc(), Transaction.id.desc()
                ).limit(10)
            )
        ).all()

    return render(
        request, "dash/transaction.html", ctx, request_row=request_row,
        transaction=transaction, kiosk=kiosk, location=location,
        timeline=timeline, other_rows=other_rows, other_count=other_count,
    )


# ------------------------------------------------------------------ security events
@router.get("/security-events")
async def security_events(
    # Security events list for this organisation, newest first.
    request: Request, type: str = "", location: str = "",
    ctx: Ctx = Depends(dashboard_ctx), session: AsyncSession = Depends(get_session),
):
    locations = await _locations(session, ctx)
    selected = _selected(ctx, locations, location)

    stmt = scoped(ctx, select(SecurityEvent), SecurityEvent.organisation_id).order_by(
        SecurityEvent.created_at.desc()
    ).limit(300)
    if type:
        stmt = stmt.where(SecurityEvent.type == type)
    if selected or not ctx.is_owner:
        stmt = stmt.join(Kiosk, Kiosk.id == SecurityEvent.kiosk_id_verified)
        if selected:
            stmt = stmt.where(Kiosk.location_id == selected)
        else:
            stmt = stmt.where(Kiosk.location_id.in_(sorted(ctx.location_ids) or [""]))
    rows = list((await session.execute(stmt)).scalars())
    ids = {e.kiosk_id_verified for e in rows if e.kiosk_id_verified}
    names = {}
    if ids:
        names = {
            k.id: k.name
            for k in (await session.execute(select(Kiosk).where(Kiosk.id.in_(ids)))).scalars()
        }
    # Summary counts for the rows in this view only (the list is capped at
    # 300), most common first, so the numbers never claim to be all-time.
    counts: dict[str, int] = {}
    for event in rows:
        counts[event.type] = counts.get(event.type, 0) + 1
    summary = [
        {
            "type": event_type,
            "label": events.LABELS.get(event_type, event_type),
            "plain": events.PLAIN.get(event_type, event_type),
            "advice": events.NEXT_STEPS.get(event_type, events.DEFAULT_ADVICE),
            "count": count,
        }
        for event_type, count in sorted(
            counts.items(), key=lambda item: (-item[1], item[0])
        )
    ]
    return render(
        request, "dash/events.html", ctx, rows=rows, names=names,
        labels=events.LABELS, plain=events.PLAIN, summary=summary,
        advice=events.NEXT_STEPS, default_advice=events.DEFAULT_ADVICE,
        type=type, locations=locations, selected=selected,
    )


# ------------------------------------------------------------------ locations
async def _locations_context(session: AsyncSession, ctx: Ctx) -> dict:
    stmt = scoped(ctx, select(Location), Location.organisation_id).order_by(Location.created_at)
    if not ctx.is_owner:
        stmt = stmt.where(Location.id.in_(sorted(ctx.location_ids) or [""]))
    rows = list((await session.execute(stmt)).scalars())
    counts = dict(
        (
            await session.execute(
                select(Kiosk.location_id, func.count()).where(
                    Kiosk.organisation_id == ctx.org_id
                ).group_by(Kiosk.location_id)
            )
        ).all()
    )
    return {"rows": rows, "counts": counts, "can_manage": ctx.is_owner}


@router.get("/locations")
async def locations(
    # Locations list with the add-location form.
    request: Request, ctx: Ctx = Depends(dashboard_ctx),
    session: AsyncSession = Depends(get_session),
):
    return render(
        request, "dash/locations.html", ctx, **await _locations_context(session, ctx)
    )


@router.post("/locations")
async def create_location(
    # Add a location to the organisation. The audit log records the change.
    request: Request, name: str = Form(...), address: str = Form(""),
    csrf: str = Form(""), ctx: Ctx = Depends(dashboard_ctx),
    session: AsyncSession = Depends(get_session),
):
    _csrf(request, csrf)
    access.require(ctx, "owner")
    from ..ids import new_id

    name = name.strip()
    if not 1 <= len(name) <= 120:
        return render(
            request, "dash/locations.html", ctx, status_code=400,
            error="The location name must be 1 to 120 characters.",
            **await _locations_context(session, ctx),
        )
    location = Location(
        id=new_id(), organisation_id=ctx.org_id, name=name,
        address=address.strip()[:200] or None,
    )
    session.add(location)
    await audit.write(
        session, organisation_id=ctx.org_id, actor_user_id=ctx.user.id,
        action="location.created", target=location.name,
    )
    await session.commit()
    return RedirectResponse("/app/locations?saved=location-added", status_code=303)


async def _location_context(session: AsyncSession, ctx: Ctx, location: Location) -> dict:
    # Data for one location page: its kiosks and inspection marks.
    kiosk_rows = list(
        (
            await session.execute(
                select(Kiosk).where(Kiosk.location_id == location.id).order_by(Kiosk.name)
            )
        ).scalars()
    )
    marks = await risk.marks(session, ctx.org_id)
    return {
        "location": location, "kiosks": kiosk_rows, "marks": marks,
        "now": datetime.now(timezone.utc),
        "can_manage": ctx.role in {"owner", "manager"},
    }


@router.get("/locations/{location_id}")
async def location_detail(
    # One location page with its kiosks and actions.
    request: Request, location_id: str, ctx: Ctx = Depends(dashboard_ctx),
    session: AsyncSession = Depends(get_session),
):
    location = await access.get_location(session, ctx, location_id)
    return render(
        request, "dash/location.html", ctx, **await _location_context(session, ctx, location)
    )


@router.post("/locations/{location_id}/address")
async def update_location_address(
    # Save a new address for the location.
    request: Request, location_id: str, address: str = Form(""), csrf: str = Form(""),
    ctx: Ctx = Depends(dashboard_ctx), session: AsyncSession = Depends(get_session),
):
    """Set or clear the street address of a location (NFR-02 size cap)."""
    _csrf(request, csrf)
    access.require(ctx, "owner", "manager")
    location = await access.get_location(session, ctx, location_id)
    address = address.strip()
    error = None
    if len(address.encode()) > MAX_ADDRESS_BYTES:
        error = f"The address must be at most {MAX_ADDRESS_BYTES} bytes."
    elif len(address) > MAX_ADDRESS_CHARS:
        error = f"The address must be at most {MAX_ADDRESS_CHARS} characters."
    if error is not None:
        return render(
            request, "dash/location.html", ctx, status_code=400, address=address,
            address_error=error, **await _location_context(session, ctx, location),
        )
    if address != (location.address or ""):
        location.address = address or None
        await audit.write(
            session, organisation_id=ctx.org_id, actor_user_id=ctx.user.id,
            action="location.address_changed", target=location.name,
        )
        await session.commit()
    return RedirectResponse(f"/app/locations/{location.id}?saved=address-saved", status_code=303)


@router.post("/locations/{location_id}/rename")
async def rename_location(
    # Rename the location. The name must be unique inside the organisation.
    request: Request, location_id: str, name: str = Form(...), csrf: str = Form(""),
    ctx: Ctx = Depends(dashboard_ctx), session: AsyncSession = Depends(get_session),
):
    _csrf(request, csrf)
    access.require(ctx, "owner")
    location = await access.get_location(session, ctx, location_id)
    name = name.strip()
    if not 1 <= len(name) <= 120:
        return render(
            request, "dash/location.html", ctx, status_code=400,
            name_error="The location name must be 1 to 120 characters.",
            **await _location_context(session, ctx, location),
        )
    location.name = name
    await audit.write(
        session, organisation_id=ctx.org_id, actor_user_id=ctx.user.id,
        action="location.renamed", target=location.name,
    )
    await session.commit()
    return RedirectResponse(f"/app/locations/{location.id}?saved=location-renamed", status_code=303)


@router.post("/locations/{location_id}/deactivate")
async def deactivate_location(
    # Deactivate the location. Its history stays, but its kiosks cannot issue.
    request: Request, location_id: str, csrf: str = Form(""),
    ctx: Ctx = Depends(dashboard_ctx), session: AsyncSession = Depends(get_session),
):
    _csrf(request, csrf)
    access.require(ctx, "owner")
    location = await access.get_location(session, ctx, location_id)
    location.status = "inactive"
    await audit.write(
        session, organisation_id=ctx.org_id, actor_user_id=ctx.user.id,
        action="location.deactivated", target=location.name,
    )
    await session.commit()
    return RedirectResponse("/app/locations?saved=location-deactivated", status_code=303)


@router.post("/locations/{location_id}/activate")
async def activate_location(
    # Make a deactivated location active again.
    request: Request, location_id: str, csrf: str = Form(""),
    ctx: Ctx = Depends(dashboard_ctx), session: AsyncSession = Depends(get_session),
):
    _csrf(request, csrf)
    access.require(ctx, "owner")
    location = await access.get_location(session, ctx, location_id)
    location.status = "active"
    await audit.write(
        session, organisation_id=ctx.org_id, actor_user_id=ctx.user.id,
        action="location.reactivated", target=location.name,
    )
    await session.commit()
    return RedirectResponse("/app/locations?saved=location-reactivated", status_code=303)


# ------------------------------------------------------------------ kiosks
@router.get("/kiosks")
async def kiosks_list(
    # All kiosks in the caller's scope, with their status and inspection marks.
    request: Request, location: str = "", ctx: Ctx = Depends(dashboard_ctx),
    session: AsyncSession = Depends(get_session),
):
    locations = await _locations(session, ctx)
    selected = _selected(ctx, locations, location)
    stmt = location_filter(
        ctx, scoped(ctx, select(Kiosk), Kiosk.organisation_id), Kiosk.location_id
    )
    if selected:
        stmt = stmt.where(Kiosk.location_id == selected)
    rows = list((await session.execute(stmt.order_by(Kiosk.name))).scalars())
    names = {location.id: location.name for location in locations}
    marks = await risk.marks(session, ctx.org_id)
    last_codes = dict(
        (
            await session.execute(
                select(PaymentRequest.kiosk_id, func.max(PaymentRequest.issued_at))
                .where(PaymentRequest.organisation_id == ctx.org_id)
                .group_by(PaymentRequest.kiosk_id)
            )
        ).all()
    )
    now = datetime.now(timezone.utc)
    marked = [k for k in rows if marks.get(k.id, {}).get("needs_inspection")]
    return render(
        request, "dash/kiosks.html", ctx, rows=rows, names=names, marks=marks,
        locations=locations, selected=selected, last_codes=last_codes,
        now=now, health=kiosks.health_counts(rows, marked, now),
        can_manage=ctx.role in {"owner", "manager"},
    )


def _euros(minor: int | None) -> str:
    # Format minor units as a plain euro text value.
    return "" if minor is None else f"{minor // 100}.{minor % 100:02d}"


def _preset_rows(kiosk) -> list[dict]:
    """Six form rows: the stored presets, then blanks for the rest."""
    stored = (kiosk.amount_presets if kiosk is not None else None) or []
    rows = [
        {
            "label": str(item.get("label", "")),
            "amount": _euros(item.get("amount_minor")),
            "duration": (
                str(item["duration_minutes"])
                if isinstance(item.get("duration_minutes"), int)
                and not isinstance(item.get("duration_minutes"), bool)
                else ""
            ),
        }
        for item in stored if isinstance(item, dict)
    ]
    rows += [{"label": "", "amount": "", "duration": ""}] * (
        kiosks.MAX_PRESETS - len(rows)
    )
    return rows[: kiosks.MAX_PRESETS]


# Kiosk settings wording is driven by the kiosk's type. A cafe kiosk shows
# only order-number wording, a library kiosk only job-code wording, a parking
# kiosk only plate/timed wording, and a neutral kiosk shows neutral options.
# A brand new kiosk has no saved type yet, so its page shows every option.
KIOSK_CONTEXT_CARDS = {
    "none": ("Nothing extra", "Example: a fixed-price wash — the customer just pays."),
    "parking_plate": ("Vehicle plate", "Example: parking — the customer types ABC 123."),
    "order_number": ("Order number", "Example: cafe — the customer types order 0042 from the till."),
    "table": ("Table number", "Example: restaurant — the customer types table 7."),
    "custom": ("Something else",
               "Example: library printing — a short print job code such as P-042. "
               "You write the label."),
}
KIOSK_LIBRARY_CARD = (
    "Job code",
    "Example: library printing — a short print job code such as P-042. "
    "You write the label.",
)
KIOSK_SCENE_CARDS = {
    "": ("Plain default background", "A plain background. Safe for any place."),
    "cafe": ("Cafe", "For a cafe."),
    "parking": ("Parking", "For parking only."),
    "library": ("Library", "For a library."),
}
KIOSK_PROFILE_CONTEXTS = {
    "general": ["none", "parking_plate", "order_number", "table", "custom"],
    "parking": ["parking_plate"],
    "cafe": ["order_number"],
    "library": ["custom"],
    "neutral": ["none", "table", "custom"],
}
KIOSK_PROFILE_SCENES = {
    "general": ["", "cafe", "parking", "library"],
    "parking": ["", "parking"],
    "cafe": ["", "cafe"],
    "library": ["", "library"],
    "neutral": [""],
}
KIOSK_PRESET_NOTES = {
    "general": "“How long the payment covers” is optional: set it for timed prices so "
               "staff check can show paid until when. Leave it empty for untimed prices.",
    "neutral": "“How long the payment covers” is optional: set it for timed prices so "
               "staff check can show paid until when. Leave it empty for untimed prices.",
    "parking": "“How long the payment covers” is optional: set it for timed parking "
               "prices (30, 60, 120 minutes) so staff check can show paid until when. "
               "Leave it empty for untimed prices.",
    "cafe": "“How long the payment covers” is optional. Leave it empty for cafe "
            "prices; staff check then shows paid today.",
    "library": "“How long the payment covers” is optional. Leave it empty for printing "
               "jobs; staff check then shows paid today.",
}


def _kiosk_profile(kiosk) -> str:
    # Pick the wording set for a kiosk: general, parking, cafe, library or neutral.
    if kiosk is None:
        return "general"
    context = kiosk.context_type or "none"
    scene = kiosk.background_scene or ""
    if context == "parking_plate":
        return "parking"
    if context == "order_number":
        return "cafe"
    if context == "custom":
        # Only a print-job custom context is library wording; a locker,
        # membership or other custom reference stays neutral.
        if kiosk_context.is_print_job(context, kiosk.context_label):
            return "library"
        return "neutral"
    if scene in ("parking", "cafe", "library"):
        return scene
    return "neutral"


def _kiosk_cards(profile: str, values: dict) -> dict:
    # Build the context and scene option cards for one kiosk profile.
    context_values = list(KIOSK_PROFILE_CONTEXTS.get(
        profile, KIOSK_PROFILE_CONTEXTS["general"]))
    current_context = values.get("context_type") or "none"
    if current_context not in context_values:
        context_values.insert(0, current_context)
    context_cards = []
    for value in context_values:
        if value == "custom" and profile == "library":
            title, example = KIOSK_LIBRARY_CARD
        else:
            title, example = KIOSK_CONTEXT_CARDS.get(
                value, KIOSK_CONTEXT_CARDS["none"])
        context_cards.append({"value": value, "title": title, "example": example})
    scene_values = list(KIOSK_PROFILE_SCENES.get(
        profile, KIOSK_PROFILE_SCENES["general"]))
    current_scene = values.get("background_scene") or ""
    if current_scene not in scene_values:
        scene_values.insert(0, current_scene)
    scene_cards = []
    for value in scene_values:
        title, example = KIOSK_SCENE_CARDS.get(value, KIOSK_SCENE_CARDS[""])
        scene_cards.append({"value": value, "title": title, "example": example})
    return {
        "kiosk_profile": profile,
        "context_cards": context_cards,
        "context_values": context_values,
        "scene_cards": scene_cards,
        "preset_note": KIOSK_PRESET_NOTES.get(
            profile, KIOSK_PRESET_NOTES["general"]),
    }


def _kiosk_form_context(session, ctx, kiosk, location, **extra) -> dict:
    # Build the template context for the create and edit kiosk forms.
    values = {
        "name": kiosk.name if kiosk else "",
        "amount_mode": (kiosk.amount_mode if kiosk else "customer"),
        "fixed_amount": _euros(kiosk.fixed_amount_minor if kiosk else None),
        "fixed_label": (kiosk.fixed_label or "") if kiosk else "",
        "max_amount": _euros(kiosk.max_amount_minor if kiosk else None),
        "allow_custom_amount": (bool(kiosk.allow_custom_amount) if kiosk else True),
        "background_scene": (kiosk.background_scene or "") if kiosk else "",
        "context_type": (kiosk.context_type or "none") if kiosk else "none",
        "context_label": (kiosk.context_label or "") if kiosk else "",
    }
    base = {
        "kiosk": kiosk, "location": location, "presets": _preset_rows(kiosk),
        "values": values,
        "has_background": bool(kiosk and kiosk.background_image),
        "default_max_minor": kiosks.DEFAULT_MAX_AMOUNT_MINOR,
        "scene_labels": kiosks.SCENE_LABELS,
        **_kiosk_cards(_kiosk_profile(kiosk), values),
    }
    base.update(extra)
    return base


def _amounts_from_form(form) -> "kiosks.AmountSettings":
    # The page draws six rows. A forged seventh is refused, not silently dropped.
    for key in form.keys():
        if key.startswith("preset_"):
            index = str(key).rsplit("_", 1)[-1]
            if index.isdigit() and int(index) > kiosks.MAX_PRESETS:
                raise kiosks.KioskError(f"A kiosk can hold {kiosks.MAX_PRESETS} price buttons.")
    # "Show ready-made price buttons" off means no presets, decided here
    # and not only by the page script clearing the hidden fields: an
    # unchecked checkbox posts nothing, so absent (or any value but the
    # checkbox's "1") clears whatever stale preset fields ride along,
    # without validating values the user just switched off.
    show_presets = form.get("show_presets") == "1"
    # The page posts hidden 0 plus checkbox 1; an old/partial post without
    # the field keeps the old default (typed amounts allowed).
    allow_values = (
        form.getlist("allow_custom_amount")
        if hasattr(form, "getlist") else [form.get("allow_custom_amount")]
    )
    allow_custom = True if not allow_values else "1" in [str(v) for v in allow_values]
    return kiosks.parse_amount_settings(
        amount_mode=form.get("amount_mode", "customer"),
        fixed_amount=form.get("fixed_amount", ""),
        fixed_label=form.get("fixed_label", ""),
        max_amount=form.get("max_amount", ""),
        allow_custom_amount=allow_custom,
        preset_labels=(
            [form.get(f"preset_label_{i}", "") for i in range(1, kiosks.MAX_PRESETS + 1)]
            if show_presets else []
        ),
        preset_amounts=(
            [form.get(f"preset_amount_{i}", "") for i in range(1, kiosks.MAX_PRESETS + 1)]
            if show_presets else []
        ),
        preset_durations=(
            [form.get(f"preset_duration_{i}", "") for i in range(1, kiosks.MAX_PRESETS + 1)]
            if show_presets else []
        ),
    )


async def _read_upload(upload, max_bytes: int = screen.MAX_BYTES) -> tuple[bytes, str]:
    # Read an uploaded file up to the size cap; return its bytes and file name.
    if upload is None or isinstance(upload, str) or not hasattr(upload, "read"):
        return b"", ""
    # Read at most one byte past the cap: an oversized upload is
    # refused by size without first loading all of it into memory.
    raw = await upload.read(max_bytes + 1)
    filename = str(getattr(upload, "filename", "") or "")
    return raw, filename


async def _upload_bytes(form) -> tuple[bytes, str]:
    # Read the background picture field from the form.
    return await _read_upload(form.get("background"), screen.MAX_BYTES)


def _kiosk_values_from_form(form, kiosk=None) -> dict:
    """The values exactly as typed, for redrawing a refused kiosk form.

    A failed edit must show the user's typed values, not silently revert
    to the stored ones; a field the form did not carry falls back to the
    stored value so a partial post cannot blank the page."""
    stored = {
        "name": kiosk.name if kiosk else "",
        "amount_mode": (kiosk.amount_mode if kiosk else "customer"),
        "fixed_amount": _euros(kiosk.fixed_amount_minor if kiosk else None),
        "fixed_label": (kiosk.fixed_label or "") if kiosk else "",
        "max_amount": _euros(kiosk.max_amount_minor if kiosk else None),
        "allow_custom_amount": (bool(kiosk.allow_custom_amount) if kiosk else True),
        "background_scene": (kiosk.background_scene or "") if kiosk else "",
        "context_type": (kiosk.context_type or "none") if kiosk else "none",
        "context_label": (kiosk.context_label or "") if kiosk else "",
    }
    values = {
        key: (str(form.get(key)) if key in form and isinstance(form.get(key), str)
              else stored[key])
        for key in stored if key != "allow_custom_amount"
    }
    if "allow_custom_amount" in form:
        allow_values = (
            form.getlist("allow_custom_amount")
            if hasattr(form, "getlist") else [form.get("allow_custom_amount")]
        )
        values["allow_custom_amount"] = "1" in [str(v) for v in allow_values]
    else:
        values["allow_custom_amount"] = stored["allow_custom_amount"]
    return values


@router.get("/locations/{location_id}/kiosks/new")
async def kiosk_new(
    # Show the create-kiosk form for one location.
    request: Request, location_id: str, ctx: Ctx = Depends(dashboard_ctx),
    session: AsyncSession = Depends(get_session),
):
    location = await access.get_location(session, ctx, location_id)
    access.require(ctx, "owner", "manager")
    context = _kiosk_form_context(session, ctx, None, location)
    return render(
        request, "dash/kiosk_new.html", ctx, error=None, secret=None, **context,
    )


@router.post("/locations/{location_id}/kiosks/new")
async def kiosk_create(
    # Create the kiosk and show its secret once on the page. The secret is
    # never stored in clear text and cannot be shown again.
    request: Request, location_id: str, ctx: Ctx = Depends(dashboard_ctx),
    session: AsyncSession = Depends(get_session),
):
    form = await request.form()
    csrf = form.get("csrf", "")
    _csrf(request, csrf)
    access.require(ctx, "owner", "manager")
    location = await access.get_location(session, ctx, location_id)
    name = str(form.get("name", ""))

    def failed(message: str):
        # Re-render the create form with the typed values and an error.
        context = _kiosk_form_context(session, ctx, None, location)
        context["values"] = _kiosk_values_from_form(form)
        context["presets"] = _preset_rows_from_form(form)
        context.update(_kiosk_cards(context["kiosk_profile"], context["values"]))
        return render(
            request, "dash/kiosk_new.html", ctx, status_code=400,
            error=message, secret=None, **context,
        )

    try:
        amounts = _amounts_from_form(form)
        scene = kiosks.parse_scene(form.get("background_scene"))
        context = kiosk_context.parse_context_settings(
            form.get("context_type"), form.get("context_label")
        )
        picture, picture_name = await _upload_bytes(form)
        if picture or picture_name:
            if not picture:
                raise kiosks.KioskError("Choose an image file.")
            screen.check_filename(picture_name, screen.TYPE_ERROR)
        kiosk, secret = await kiosks.enrol(
            session, ctx, location_id=location.id, name=name, amounts=amounts,
            background=picture or None, scene=scene, context=context,
        )
    except (kiosks.KioskError, kiosk_context.ContextError, screen.ImageError) as exc:
        return failed(str(exc))
    return templates.TemplateResponse(
        request, "dash/kiosk_new.html",
        {"settings": get_settings(), "ctx": ctx, "csrf": csrf, "user": ctx.user,
         "location": location, "error": None, "kiosk": kiosk, "secret": secret},
    )


@router.get("/kiosks/{kiosk_id}")
async def kiosk_detail(
    # One kiosk page: settings form, actions and the secret rotation box.
    request: Request, kiosk_id: str, ctx: Ctx = Depends(dashboard_ctx),
    session: AsyncSession = Depends(get_session),
):
    kiosk = await access.get_kiosk(session, ctx, kiosk_id)
    location = await session.get(Location, kiosk.location_id)
    marks = await risk.marks(session, ctx.org_id)
    return render(
        request, "dash/kiosk.html", ctx, **{
            **_kiosk_form_context(session, ctx, kiosk, location),
            "mark": marks.get(kiosk.id),
            "now": datetime.now(timezone.utc),
            "can_manage": ctx.role in {"owner", "manager"},
            "error": None,
        },
    )


def _preset_rows_from_form(form) -> list[dict]:
    # Same rule as _amounts_from_form: toggle off, presets are gone, so a
    # failed form must not redraw them as switched back on.
    if form.get("show_presets") != "1":
        return [
            {"label": "", "amount": "", "duration": ""}
            for _ in range(kiosks.MAX_PRESETS)
        ]
    return [
        {"label": str(form.get(f"preset_label_{i}", "")),
         "amount": str(form.get(f"preset_amount_{i}", "")),
         "duration": str(form.get(f"preset_duration_{i}", ""))}
        for i in range(1, kiosks.MAX_PRESETS + 1)
    ]


@router.post("/kiosks/{kiosk_id}/settings")
async def kiosk_settings(
    # Save the kiosk settings: amount mode, presets, context, name and picture.
    request: Request, kiosk_id: str, ctx: Ctx = Depends(dashboard_ctx),
    session: AsyncSession = Depends(get_session),
):
    """Change what this kiosk shows and charges. Owner and manager only (FR-25)."""
    form = await request.form()
    _csrf(request, form.get("csrf", ""))
    access.require(ctx, "owner", "manager")
    kiosk = await access.get_kiosk(session, ctx, kiosk_id)
    location = await session.get(Location, kiosk.location_id)

    def failed(message: str):
        # Redraw with the typed values preserved: only the stored row is
        # unchanged by a refused form, never the user's typing.
        context = _kiosk_form_context(session, ctx, kiosk, location)
        context["values"] = _kiosk_values_from_form(form, kiosk)
        context["presets"] = _preset_rows_from_form(form)
        context.update(_kiosk_cards(context["kiosk_profile"], context["values"]))
        return render(
            request, "dash/kiosk.html", ctx, status_code=400, error=message,
            can_manage=True, mark=None, form_dirty=True, **context,
        )

    # The page hides the form for a revoked kiosk; a forged post must not
    # change one either. Revocation is final (FR-18).
    if kiosk.status == "revoked":
        return failed("A disconnected kiosk cannot be changed.")

    # All checks run before the row changes, so a bad form leaves it as it was.
    # Context is stored even when FEATURE_KIOSK_CONTEXT is off; the flag only
    # pauses asking customers, it does not erase the configuration.
    try:
        values = _amounts_from_form(form)
        # A form without the field leaves the stored scene alone.
        scene = kiosks.parse_scene(form.get("background_scene")) if "background_scene" in form else None
        context = (
            kiosk_context.parse_context_settings(
                form.get("context_type"), form.get("context_label")
            )
            if "context_type" in form else None
        )
    except (kiosks.KioskError, kiosk_context.ContextError) as exc:
        return failed(str(exc))
    picture, picture_name = await _upload_bytes(form)
    prepared = None
    if picture or picture_name:
        if not picture:
            return failed("Choose an image file.")
        try:
            prepared = screen.prepare(picture, filename=picture_name)
        except screen.ImageError as exc:
            return failed(str(exc))

    changed = kiosks.apply_amount_settings(kiosk, values)
    if context is not None:
        changed += kiosk_context.apply_context_settings(kiosk, context)
    if "background_scene" in form:
        changed += kiosks.apply_scene(kiosk, scene)
    if prepared is not None:
        kiosks.set_background(kiosk, *prepared)

    if changed:
        await audit.write(
            session, organisation_id=ctx.org_id, actor_user_id=ctx.user.id,
            action="kiosk.settings_updated",
            target=f"{kiosk.name}: {', '.join(changed)}",
        )
    if picture:
        await audit.write(
            session, organisation_id=ctx.org_id, actor_user_id=ctx.user.id,
            action="kiosk.background_updated", target=kiosk.name,
        )
    await session.commit()
    return RedirectResponse(f"/app/kiosks/{kiosk.id}?saved=kiosk-saved", status_code=303)


@router.post("/kiosks/{kiosk_id}/background/remove")
async def kiosk_background_remove(
    # Remove the uploaded screen picture, back to the default scene.
    request: Request, kiosk_id: str, csrf: str = Form(""),
    ctx: Ctx = Depends(dashboard_ctx), session: AsyncSession = Depends(get_session),
):
    _csrf(request, csrf)
    access.require(ctx, "owner", "manager")
    kiosk = await access.get_kiosk(session, ctx, kiosk_id)
    removed = kiosk.status != "revoked" and kiosks.clear_background(kiosk)
    if removed:
        await audit.write(
            session, organisation_id=ctx.org_id, actor_user_id=ctx.user.id,
            action="kiosk.background_removed", target=kiosk.name,
        )
        await session.commit()
    # Only claim a picture was removed when one was actually removed.
    suffix = "?saved=kiosk-picture-removed" if removed else ""
    return RedirectResponse(f"/app/kiosks/{kiosk.id}{suffix}", status_code=303)


@router.post("/kiosks/{kiosk_id}/rotate")
async def kiosk_rotate(
    # Rotate the kiosk secret. The old secret stops working at once, and the
    # new one is shown once as a secret card.
    request: Request, kiosk_id: str, csrf: str = Form(""),
    ctx: Ctx = Depends(dashboard_ctx), session: AsyncSession = Depends(get_session),
):
    """A new secret in place. The old one stops working as soon as this commits."""
    _csrf(request, csrf)
    access.require(ctx, "owner", "manager")
    access.require_not_demo(ctx)
    try:
        kiosk, secret = await kiosks.rotate_secret(session, ctx, kiosk_id)
    except kiosks.KioskError:
        return RedirectResponse(f"/app/kiosks/{kiosk_id}", status_code=303)
    location = await session.get(Location, kiosk.location_id)
    marks = await risk.marks(session, ctx.org_id)
    return render(
        request, "dash/kiosk.html", ctx, secret=secret, error=None, can_manage=True,
        mark=marks.get(kiosk.id),
        **_kiosk_form_context(session, ctx, kiosk, location),
    )


@router.post("/kiosks/{kiosk_id}/{action}")
async def kiosk_action(
    request: Request, kiosk_id: str, action: str, csrf: str = Form(""),
    ctx: Ctx = Depends(dashboard_ctx), session: AsyncSession = Depends(get_session),
):
    # Owner or manager action: enable, disable or revoke one kiosk.
    _csrf(request, csrf)
    access.require(ctx, "owner", "manager")
    statuses = {"enable": "active", "disable": "disabled", "revoke": "revoked"}
    if action not in statuses:
        raise access.not_found()
    if action == "revoke":
        access.require_not_demo(ctx)
    try:
        kiosk = await kiosks.set_status(session, ctx, kiosk_id, statuses[action])
    except kiosks.KioskError:
        return RedirectResponse(f"/app/kiosks/{kiosk_id}", status_code=303)
    return RedirectResponse(
        f"/app/kiosks/{kiosk.id}?saved=kiosk-"
        + {"enable": "enabled", "disable": "disabled", "revoke": "revoked"}[action],
        status_code=303,
    )


# ------------------------------------------------------------------ settings
MAX_ORG_NAME = 120
# A location address is text. The page that carries it also shows the payment
# address of the kiosk, and the longest one measured is 245 bytes (NFR-02), so
# the same cap is used here. The column itself holds 200 characters.
MAX_ADDRESS_CHARS = 200
MAX_ADDRESS_BYTES = 245


async def _settings_context(session: AsyncSession, ctx: Ctx) -> dict:
    # Data for the settings page: signing key, counts, plan and usage.
    key = (
        await session.execute(
            select(SigningKey)
            .where(
                SigningKey.organisation_id == ctx.org_id, SigningKey.retired_at.is_(None)
            )
            .order_by(SigningKey.created_at.desc())
        )
    ).scalars().first()
    locations = await _locations(session, ctx)
    members = (
        await session.execute(
            select(func.count()).select_from(Membership).where(
                Membership.organisation_id == ctx.org_id,
                Membership.deactivated_at.is_(None),
            )
        )
    ).scalar_one()
    # Owner plan/usage mirror: the same plan label and estate counts the
    # operator sees, in plain words. Pricing is a proposal and billing is
    # simulated, so the estimate is labelled as such and the proposed
    # limits are shown as not enforced -- never as a bill or a block.
    plan = plans.get_plan(getattr(ctx.organisation, "plan", "free") or "free")
    active_locations = sum(1 for row in locations if row.status == "active")
    kiosk_counts = dict(
        (
            await session.execute(
                select(Kiosk.status, func.count()).where(
                    Kiosk.organisation_id == ctx.org_id
                ).group_by(Kiosk.status)
            )
        ).all()
    )
    active_kiosks = kiosk_counts.get("active", 0)
    # Same health language and counts as Overview and Kiosks, so the
    # owner sees one set of numbers everywhere.
    all_kiosks = list((await session.execute(
        select(Kiosk).where(Kiosk.organisation_id == ctx.org_id)
    )).scalars())
    marks = await risk.marks(session, ctx.org_id)
    marked_kiosks = [k for k in all_kiosks if marks.get(k.id, {}).get("needs_inspection")]
    kiosk_health = kiosks.health_counts(all_kiosks, marked_kiosks)
    # Same basis as /ops (ops_metrics): the Vilnius calendar month, so
    # the owner mirror and the operator page never disagree at month end.
    local_now = datetime.now(timezone.utc).astimezone(VILNIUS)
    month_start = datetime.combine(
        local_now.date().replace(day=1), clock_time.min, tzinfo=VILNIUS,
    )
    codes_this_month = (
        await session.execute(
            select(func.count()).select_from(PaymentRequest).where(
                PaymentRequest.organisation_id == ctx.org_id,
                PaymentRequest.issued_at >= month_start,
            )
        )
    ).scalar_one()
    plan_usage = {
        "plan": plan,
        "active_locations": active_locations,
        "active_kiosks": active_kiosks,
        "members": members,
        "codes_this_month": codes_this_month,
        "estimated_minor": plans.estimated_monthly_minor(
            plan.key, active_kiosks, active_locations
        ),
        "limit_text": plans.limit_text,
    }
    base = get_settings().app_base_url.rstrip("/")
    return {
        "key": key, "locations": locations, "members": members,
        "plan_usage": plan_usage, "kiosk_health": kiosk_health,
        "json_url": f"{base}/.well-known/signum/{ctx.org_id}.json",
        "pem_url": f"{base}/.well-known/signum/{ctx.org_id}.pem",
        "ttl": get_settings().qr_ttl_seconds,
        "has_logo": bool(ctx.organisation.logo_image),
        "logo_url": (
            f"/org/{ctx.org_id}/logo?v={int(ctx.organisation.logo_updated_at.timestamp())}"
            if ctx.organisation.logo_image and ctx.organisation.logo_updated_at
            else f"/org/{ctx.org_id}/logo"
        ),
    }


@router.get("/settings")
async def settings_page(
    # Organisation settings page, with the actions limited by role.
    request: Request, ctx: Ctx = Depends(dashboard_ctx),
    session: AsyncSession = Depends(get_session),
):
    return render(request, "dash/settings.html", ctx, **await _settings_context(session, ctx))


@router.post("/settings/close")
async def close_shop(
    # Owner only: close the shop. Staff are signed out on their next request.
    # The owner keeps a session so the same page can reopen it.
    request: Request, confirm: str = Form(""), csrf: str = Form(""),
    ctx: Ctx = Depends(dashboard_ctx), session: AsyncSession = Depends(get_session),
):
    """Close the shop after a typed confirmation. Nothing is deleted."""
    _csrf(request, csrf)
    access.require(ctx, "owner")
    try:
        await orgs.close_shop(session, ctx, confirm=confirm)
    except orgs.ShopError as exc:
        return render(
            request, "dash/settings.html", ctx, status_code=400,
            close_error=str(exc), **await _settings_context(session, ctx),
        )
    return RedirectResponse("/app/settings", status_code=303)


@router.post("/settings/reopen")
async def reopen_shop(
    # Owner only: reopen a closed shop.
    request: Request, csrf: str = Form(""), user: User = Depends(require_user),
    data=Depends(get_session_data), session: AsyncSession = Depends(get_session),
):
    """The owner brings the shop back after a close. The closed page links here."""
    sessions.require_csrf(data, csrf)
    ctx = await access.resolve(
        session, user, data.organisation_id if data else None, allow_closed=True
    )
    access.require(ctx, "owner")
    try:
        await orgs.reopen_shop(session, ctx)
    except orgs.ShopError as exc:
        # Suspended shops stay suspended: only the operator resumes
        # them. Only a closed shop can be reopened by its owner.
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    return RedirectResponse("/app/settings?saved=org-reopened", status_code=303)


@router.post("/settings/name")
async def rename_organisation(
    # Owner only: change the organisation display name.
    request: Request, name: str = Form(...), csrf: str = Form(""),
    ctx: Ctx = Depends(dashboard_ctx), session: AsyncSession = Depends(get_session),
):
    """Rename the organisation. The same rule as registration: trim, 2 to 120."""
    _csrf(request, csrf)
    access.require(ctx, "owner")
    name = name.strip()
    data = await _settings_context(session, ctx)
    if not 2 <= len(name) <= MAX_ORG_NAME:
        return render(
            request, "dash/settings.html", ctx, status_code=400,
            name_error=f"The organisation name must be 2 to {MAX_ORG_NAME} characters.",
            **data,
        )
    if orgs.is_reserved_demo_name(name) and not ctx.organisation.is_demo:
        return render(
            request, "dash/settings.html", ctx, status_code=400,
            name_error="That organisation name is reserved for the demo.",
            **data,
        )
    if name != ctx.organisation.name:
        ctx.organisation.name = name
        await audit.write(
            session, organisation_id=ctx.org_id, actor_user_id=ctx.user.id,
            action="org.renamed", target=name,
        )
        await session.commit()
    return RedirectResponse("/app/settings?saved=org-renamed", status_code=303)


@router.post("/settings/logo")
async def upload_logo(
    # Owner only: upload a company logo. The file is checked and shrunk
    # by services/screen.prepare_logo before it is stored in the row.
    request: Request, ctx: Ctx = Depends(dashboard_ctx),
    session: AsyncSession = Depends(get_session),
):
    """The company logo shown on the kiosk header. Owner only."""
    form = await request.form()
    _csrf(request, form.get("csrf", ""))
    access.require(ctx, "owner")
    upload = form.get("logo")
    raw, filename = await _read_upload(upload, screen.MAX_LOGO_BYTES)
    try:
        prepared = screen.prepare_logo(raw, filename=filename)
    except screen.ImageError as exc:
        return render(
            request, "dash/settings.html", ctx, status_code=400,
            logo_error=str(exc), **await _settings_context(session, ctx),
        )
    ctx.organisation.logo_image, ctx.organisation.logo_mime = prepared
    ctx.organisation.logo_updated_at = datetime.now(timezone.utc)
    await audit.write(
        session, organisation_id=ctx.org_id, actor_user_id=ctx.user.id,
        action="org.logo_updated", target=ctx.organisation.name,
    )
    await session.commit()
    return RedirectResponse("/app/settings?saved=logo-saved", status_code=303)


@router.post("/settings/logo/remove")
async def remove_logo(
    # Owner only: remove the company logo.
    request: Request, csrf: str = Form(""),
    ctx: Ctx = Depends(dashboard_ctx), session: AsyncSession = Depends(get_session),
):
    """Remove the company logo. The kiosk goes back to the Signum mark."""
    _csrf(request, csrf)
    access.require(ctx, "owner")
    if ctx.organisation.logo_image is not None:
        ctx.organisation.logo_image = None
        ctx.organisation.logo_mime = None
        ctx.organisation.logo_updated_at = None
        await audit.write(
            session, organisation_id=ctx.org_id, actor_user_id=ctx.user.id,
            action="org.logo_removed", target=ctx.organisation.name,
        )
        await session.commit()
    return RedirectResponse("/app/settings?saved=logo-removed", status_code=303)


# ------------------------------------------------------------------ public key
@router.get("/public-key")
async def public_key(
    # Show the active public signing key of the organisation for checking codes.
    request: Request, ctx: Ctx = Depends(dashboard_ctx),
    session: AsyncSession = Depends(get_session),
):
    key = (
        await session.execute(
            select(SigningKey)
            .where(SigningKey.organisation_id == ctx.org_id, SigningKey.retired_at.is_(None))
            .order_by(SigningKey.created_at.desc())
        )
    ).scalars().first()
    base = get_settings().app_base_url.rstrip("/")
    json_url = f"{base}/.well-known/signum/{ctx.org_id}.json"
    pem_url = f"{base}/.well-known/signum/{ctx.org_id}.pem"
    return render(
        request, "dash/public_key.html", ctx, key=key, json_url=json_url,
        pem_url=pem_url,
    )


# ------------------------------------------------------------------ users
async def _users_context(session: AsyncSession, ctx: Ctx) -> dict:
    """The members, their location scope and the locations, in three queries."""
    rows = (
        await session.execute(
            select(Membership, User)
            .join(User, User.id == Membership.user_id)
            .where(Membership.organisation_id == ctx.org_id)
            .order_by(Membership.created_at)
        )
    ).all()
    links = (
        await session.execute(
            select(MembershipLocation.membership_id, MembershipLocation.location_id)
            .join(Membership, Membership.id == MembershipLocation.membership_id)
            .where(Membership.organisation_id == ctx.org_id)
        )
    ).all()
    scope: dict[str, list[str]] = {}
    for membership_id, location_id in links:
        scope.setdefault(membership_id, []).append(location_id)
    locations_all = list(
        (
            await session.execute(
                select(Location).where(Location.organisation_id == ctx.org_id).order_by(Location.name)
            )
        ).scalars()
    )
    # Pending invitations, visible to the owner who sent them. The link
    # itself is never shown again (only its hash is stored); this list
    # says who was invited, as what, for which locations and until when.
    # Revoking (security branch) burns used_at, so a revoked link simply
    # leaves this list; there is no revoked_at column to read.
    invite_rows = list(
        (
            await session.execute(
                select(Invitation).where(
                    Invitation.organisation_id == ctx.org_id,
                    Invitation.used_at.is_(None),
                ).order_by(Invitation.created_at.desc())
            )
        ).scalars()
    )
    invite_links = dict()
    if invite_rows:
        for invitation_id, location_id in (
            await session.execute(
                select(InvitationLocation.invitation_id, InvitationLocation.location_id)
                .where(InvitationLocation.invitation_id.in_([row.id for row in invite_rows]))
            )
        ).all():
            invite_links.setdefault(invitation_id, []).append(location_id)
    location_names = {row.id: row.name for row in locations_all}
    now = datetime.now(timezone.utc)
    pending_invites = []
    for row in invite_rows:
        expires = row.expires_at
        if expires is not None and expires.tzinfo is None:
            expires = expires.replace(tzinfo=timezone.utc)
        status = "expired" if expires is not None and expires <= now else "pending"
        pending_invites.append({
            "id": row.id, "email": row.email, "role": row.role,
            "expires_at": row.expires_at, "created_at": row.created_at,
            "status": status,
            "locations": [
                location_names.get(location_id, location_id)
                for location_id in invite_links.get(row.id, [])
            ],
            # Wired to POST /app/users/invitations/{id}/revoke; the
            # route/service re-check owner and demo, this only hides
            # a button that could never succeed.
            "can_revoke": status == "pending" and ctx.is_owner
            and not ctx.organisation.is_demo and not ctx.user.is_demo,
        })
    owner_count = sum(
        1 for membership, _member in rows
        if membership.role == "owner" and not membership.deactivated_at
    )
    return {
        "rows": rows, "scope": scope, "locations_all": locations_all,
        "pending_invites": pending_invites, "owner_count": owner_count,
    }


@router.get("/users")
async def users(
    # Staff and roles page: members, pending invitations and the invite form.
    request: Request, ctx: Ctx = Depends(dashboard_ctx),
    session: AsyncSession = Depends(get_session),
):
    # Owners manage members and invites; managers may open the Staff section
    # read-only to find the link to /staff-check.
    access.require(ctx, "owner", "manager")
    return render(
        request, "dash/users.html", ctx, invite_link=None, error=None,
        **await _users_context(session, ctx),
    )


@router.post("/users/invite")
async def invite_user(
    # Owner only: create an invitation link for an email address and role.
    # The raw token is shown once in the link.
    request: Request, email: str = Form(...), role: str = Form("viewer"),
    location_ids: list[str] = Form([]), csrf: str = Form(""),
    ctx: Ctx = Depends(dashboard_ctx), session: AsyncSession = Depends(get_session),
):
    _csrf(request, csrf)
    access.require(ctx, "owner")
    try:
        invitation, raw = await orgs.invite(
            session, ctx, email=email, role=role, location_ids=location_ids,
            settings=get_settings(),
        )
    except orgs.InviteError as exc:
        return render(
            request, "dash/users.html", ctx, status_code=400, invite_link=None,
            error=str(exc), **await _users_context(session, ctx),
        )
    link = f"{get_settings().app_base_url.rstrip('/')}/invite/{raw}"
    return render(
        request, "dash/users.html", ctx, invite_link=link, error=None,
        invite_expires=invitation.expires_at, **await _users_context(session, ctx),
    )


@router.post("/users/invitations/{invitation_id}/revoke")
async def revoke_invitation(
    # Owner only: revoke a pending invitation so its link stops working.
    request: Request, invitation_id: str, csrf: str = Form(""),
    ctx: Ctx = Depends(dashboard_ctx), session: AsyncSession = Depends(get_session),
):
    _csrf(request, csrf)
    access.require(ctx, "owner")
    try:
        await orgs.revoke_invitation(session, ctx, invitation_id)
    except orgs.InviteError as exc:
        return render(
            request, "dash/users.html", ctx, status_code=400, invite_link=None,
            error=str(exc), **await _users_context(session, ctx),
        )
    return RedirectResponse("/app/users", status_code=303)


@router.post("/users/{membership_id}/role")
async def change_role(
    # Owner only: change a member's role. The last owner cannot be demoted.
    request: Request, membership_id: str, role: str = Form(...), csrf: str = Form(""),
    ctx: Ctx = Depends(dashboard_ctx), session: AsyncSession = Depends(get_session),
):
    _csrf(request, csrf)
    access.require(ctx, "owner")
    try:
        await orgs.change_role(session, ctx, membership_id, role)
    except orgs.InviteError as exc:
        return render(
            request, "dash/users.html", ctx, status_code=400, invite_link=None,
            error=str(exc), **await _users_context(session, ctx),
        )
    return RedirectResponse("/app/users?saved=role-changed", status_code=303)


@router.post("/users/{membership_id}/deactivate")
async def deactivate_user(
    # Owner only: deactivate a member. Access ends at once; history is kept.
    request: Request, membership_id: str, csrf: str = Form(""),
    ctx: Ctx = Depends(dashboard_ctx), session: AsyncSession = Depends(get_session),
):
    _csrf(request, csrf)
    access.require(ctx, "owner")
    try:
        await orgs.deactivate_member(session, ctx, membership_id)
    except orgs.InviteError as exc:
        return render(
            request, "dash/users.html", ctx, status_code=400, invite_link=None,
            error=str(exc), **await _users_context(session, ctx),
        )
    return RedirectResponse("/app/users?saved=member-deactivated", status_code=303)


# ------------------------------------------------------------------ audit and profile
@router.get("/audit")
async def audit_log(
    # Audit log page for this organisation, newest first.
    request: Request, ctx: Ctx = Depends(dashboard_ctx),
    session: AsyncSession = Depends(get_session),
):
    access.require(ctx, "owner")
    raw_rows = (
        await session.execute(
            select(AuditLog, User.email)
            .outerjoin(User, User.id == AuditLog.actor_user_id)
            .where(AuditLog.organisation_id == ctx.org_id)
            .order_by(AuditLog.created_at.desc())
            .limit(300)
        )
    ).all()
    # New rows store human-readable targets. Old rows that stored an internal
    # key, member or device ID are shown by name/role label instead, so the
    # audit page never exposes an internal ID.
    rows = []
    for entry, email in raw_rows:
        target = entry.target or ""
        if entry.action == "signing_key.created" and audit.looks_like_id(target):
            target = ctx.organisation.name
        elif entry.action in {"member.role_changed", "member.deactivated"} \
                and audit.looks_like_id(target):
            target = "Team member"
        elif entry.action in {"check.device_enrolled", "check.device_revoked",
                              "check.device_used"}:
            target = audit.strip_id_parts(target) or "Staff-check device"
        rows.append({"entry": entry, "email": email, "target": target})
    return render(request, "dash/audit.html", ctx, rows=rows)


@router.get("/me")
async def profile(
    # My account page with links to password change and two-factor settings.
    request: Request, ctx: Ctx = Depends(dashboard_ctx),
    session: AsyncSession = Depends(get_session),
):
    memberships = await orgs.memberships_of(session, ctx.user.id)
    names = {}
    if memberships:
        ids = [m.organisation_id for m in memberships]
        names = {
            o.id: o.name
            for o in (
                await session.execute(select(orgs.Organisation).where(orgs.Organisation.id.in_(ids)))
            ).scalars()
        }
    return render(request, "dash/me.html", ctx, memberships=memberships, names=names)
