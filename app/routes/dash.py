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

import segno
from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse, Response
from sqlalchemy import func, literal_column, select
from sqlalchemy.ext.asyncio import AsyncSession

from .. import access
from ..access import Ctx, location_filter, scoped
from ..db import get_session
from ..deps import dashboard_ctx, get_session_data, require_user
from ..models import (
    AuditLog, Kiosk, Location, Membership, MembershipLocation, PaymentRequest,
    SecurityEvent, SigningKey, Transaction, User,
)
from ..security import payload as payload_mod
from ..security import sessions
from ..services import audit, events, kiosks, orgs, risk, screen
from ..services.payments import address_for
from ..settings import get_settings
from ..templating import templates

router = APIRouter(prefix="/app")


def _csrf(request: Request, token: str) -> None:
    data = sessions.load(request, get_settings().session_secret)
    sessions.require_csrf(data, token)


def render(request: Request, template: str, ctx: Ctx, *, status_code: int = 200, **extra):
    data = sessions.load(request, get_settings().session_secret)
    base = {
        "settings": get_settings(),
        "ctx": ctx,
        "csrf": data.csrf if data else "",
        "user": ctx.user,
        "today": datetime.now(timezone.utc),
    }
    base.update(extra)
    return templates.TemplateResponse(request, template, base, status_code=status_code)


async def _locations(session: AsyncSession, ctx: Ctx) -> list[Location]:
    stmt = scoped(ctx, select(Location), Location.organisation_id).order_by(Location.name)
    if not ctx.is_owner:
        stmt = stmt.where(Location.id.in_(sorted(ctx.location_ids) or [""]))
    return list((await session.execute(stmt)).scalars())


def _selected(ctx: Ctx, locations: list[Location], value: str) -> str:
    allowed = {location.id for location in locations}
    return value if value in allowed else ""


# ------------------------------------------------------------------ overview
@router.get("")
@router.get("/")
async def overview(
    request: Request, location: str = "", ctx: Ctx = Depends(dashboard_ctx),
    session: AsyncSession = Depends(get_session),
):
    page_started = time.perf_counter()
    start = access.today_start()
    locations = await _locations(session, ctx)
    selected = _selected(ctx, locations, location)

    base = (
        select(func.count(), func.coalesce(func.sum(Transaction.amount_minor), 0))
        .join(PaymentRequest, PaymentRequest.id == Transaction.payment_request_id)
        .join(Kiosk, Kiosk.id == PaymentRequest.kiosk_id)
        .where(
            PaymentRequest.organisation_id == ctx.org_id,
            Transaction.status == "approved",
            Transaction.created_at >= start,
        )
    )
    if selected:
        base = base.where(Kiosk.location_id == selected)
    base = location_filter(ctx, base, Kiosk.location_id)
    paid_count, paid_amount = (await session.execute(base)).one()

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

    return render(
        request, "dash/overview.html", ctx,
        paid_count=paid_count, paid_amount=paid_amount, refused=refused,
        kiosks=kiosk_rows, marked=marked, recent=recent, kiosk_names=kiosk_names,
        payments=payments, labels=events.LABELS,
        locations=locations, selected=selected,
        spark=spark, spark_line=spark_line, spark_total=spark_total, tech=tech,
    )


# ------------------------------------------------------------------ transactions
@router.get("/transactions")
async def transactions(
    request: Request, status: str = "", location: str = "",
    ctx: Ctx = Depends(dashboard_ctx), session: AsyncSession = Depends(get_session),
):
    locations = await _locations(session, ctx)
    selected = _selected(ctx, locations, location)

    stmt = (
        select(Transaction, PaymentRequest, Kiosk)
        .join(PaymentRequest, PaymentRequest.id == Transaction.payment_request_id)
        .join(Kiosk, Kiosk.id == PaymentRequest.kiosk_id)
        .where(PaymentRequest.organisation_id == ctx.org_id)
        .order_by(Transaction.created_at.desc())
        .limit(200)
    )
    if status in {"approved", "declined"}:
        stmt = stmt.where(Transaction.status == status)
    if selected:
        stmt = stmt.where(Kiosk.location_id == selected)
    stmt = location_filter(ctx, stmt, Kiosk.location_id)
    rows = (await session.execute(stmt)).all()
    today = datetime.now().astimezone().date()
    return render(
        request, "dash/transactions.html", ctx, rows=rows, status=status,
        locations=locations, selected=selected,
        export_start=(today - timedelta(days=29)).isoformat(), export_end=today.isoformat(),
    )


# ------------------------------------------------------------------ CSV export
MAX_EXPORT_DAYS = 366


def _export_days(start: str, end: str) -> tuple[datetime, datetime, str]:
    """Two local midnights and the file suffix. Raises ValueError on bad input."""
    today = datetime.now().astimezone().date()
    end_day = today if not end else datetime.strptime(end, "%Y-%m-%d").date()
    start_day = end_day - timedelta(days=29) if not start else datetime.strptime(start, "%Y-%m-%d").date()
    if start_day > end_day:
        raise ValueError("The first date must be before the second one.")
    if (end_day - start_day).days + 1 > MAX_EXPORT_DAYS:
        raise ValueError("Choose a range of one year or less.")
    first = datetime.combine(start_day, clock_time.min).astimezone(timezone.utc)
    last = datetime.combine(end_day + timedelta(days=1), clock_time.min).astimezone(timezone.utc)
    return first, last, f"{start_day.isoformat()}_{end_day.isoformat()}"


def _slug(text: str) -> str:
    cleaned = "".join(ch.lower() if ch.isalnum() else "-" for ch in text)
    return "-".join(part for part in cleaned.split("-") if part)[:40] or "shop"


@router.get("/transactions/export")
async def export_transactions(
    request: Request, start: str = "", end: str = "", location: str = "",
    ctx: Ctx = Depends(dashboard_ctx), session: AsyncSession = Depends(get_session),
):
    """One CSV row per transaction in a date range. Owner only, one year at most."""
    access.require(ctx, "owner")
    try:
        first, last, suffix = _export_days(start, end)
    except ValueError as exc:
        return templates.TemplateResponse(
            request, "errors/400.html",
            {"message": f"{exc} Use the form on the transactions page."}, status_code=400,
        )

    locations = await _locations(session, ctx)
    selected = _selected(ctx, locations, location)
    stmt = (
        select(Transaction, PaymentRequest, Kiosk)
        .join(PaymentRequest, PaymentRequest.id == Transaction.payment_request_id)
        .join(Kiosk, Kiosk.id == PaymentRequest.kiosk_id)
        .where(
            PaymentRequest.organisation_id == ctx.org_id,
            Transaction.created_at >= first,
            Transaction.created_at < last,
        )
        .order_by(Transaction.created_at)
    )
    if selected:
        stmt = stmt.where(Kiosk.location_id == selected)
    stmt = location_filter(ctx, stmt, Kiosk.location_id)
    rows = (await session.execute(stmt)).all()
    names = {location.id: location.name for location in locations}

    buffer = io.StringIO()
    writer = csv.writer(buffer, quoting=csv.QUOTE_MINIMAL, lineterminator="\r\n")
    writer.writerow(
        ["created_at", "amount", "currency", "status", "location", "kiosk", "request_id"]
    )
    for transaction, request_row, kiosk in rows:
        writer.writerow([
            transaction.created_at.astimezone().isoformat(sep=" ", timespec="seconds"),
            f"{transaction.amount_minor // 100}.{transaction.amount_minor % 100:02d}",
            request_row.currency,
            transaction.status,
            names.get(kiosk.location_id, kiosk.location_id),
            kiosk.name,
            request_row.id,
        ])

    filename = f"signum-{_slug(ctx.organisation.name)}-{suffix}.csv"
    return Response(
        content=buffer.getvalue().encode("utf-8"),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/transactions/{request_id}")
async def transaction_detail(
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

    # Only events that belong to the same kiosk, and only inside the caller's scope.
    event_stmt = (
        select(SecurityEvent)
        .where(
            SecurityEvent.organisation_id == ctx.org_id,
            SecurityEvent.kiosk_id_verified == request_row.kiosk_id,
        )
        .order_by(SecurityEvent.created_at.desc())
        .limit(5)
    )
    if not ctx.is_owner:
        event_stmt = event_stmt.join(
            Kiosk, Kiosk.id == SecurityEvent.kiosk_id_verified
        ).where(Kiosk.location_id.in_(sorted(ctx.location_ids) or [""]))
    event_rows = list((await session.execute(event_stmt)).scalars())

    return render(
        request, "dash/transaction.html", ctx, request_row=request_row,
        transaction=transaction, kiosk=kiosk, location=location,
        events=event_rows, labels=events.LABELS,
    )


# ------------------------------------------------------------------ security events
@router.get("/security-events")
async def security_events(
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
    return render(
        request, "dash/events.html", ctx, rows=rows, names=names,
        labels=events.LABELS, type=type, locations=locations, selected=selected,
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
    request: Request, ctx: Ctx = Depends(dashboard_ctx),
    session: AsyncSession = Depends(get_session),
):
    return render(
        request, "dash/locations.html", ctx, **await _locations_context(session, ctx)
    )


@router.post("/locations")
async def create_location(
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
    return RedirectResponse("/app/locations", status_code=303)


async def _location_context(session: AsyncSession, ctx: Ctx, location: Location) -> dict:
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
        "can_manage": ctx.role in {"owner", "manager"},
    }


@router.get("/locations/{location_id}")
async def location_detail(
    request: Request, location_id: str, ctx: Ctx = Depends(dashboard_ctx),
    session: AsyncSession = Depends(get_session),
):
    location = await access.get_location(session, ctx, location_id)
    return render(
        request, "dash/location.html", ctx, **await _location_context(session, ctx, location)
    )


@router.post("/locations/{location_id}/address")
async def update_location_address(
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
    return RedirectResponse(f"/app/locations/{location.id}", status_code=303)


@router.post("/locations/{location_id}/rename")
async def rename_location(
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
    return RedirectResponse(f"/app/locations/{location.id}", status_code=303)


@router.post("/locations/{location_id}/deactivate")
async def deactivate_location(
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
    return RedirectResponse("/app/locations", status_code=303)


@router.post("/locations/{location_id}/activate")
async def activate_location(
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
    return RedirectResponse("/app/locations", status_code=303)


# ------------------------------------------------------------------ kiosks
@router.get("/kiosks")
async def kiosks_list(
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
    return render(
        request, "dash/kiosks.html", ctx, rows=rows, names=names, marks=marks,
        locations=locations, selected=selected, last_codes=last_codes,
        now=datetime.now(timezone.utc),
        can_manage=ctx.role in {"owner", "manager"},
    )


def _euros(minor: int | None) -> str:
    return "" if minor is None else f"{minor // 100}.{minor % 100:02d}"


def _preset_rows(kiosk) -> list[dict]:
    """Six form rows: the stored presets, then blanks for the rest."""
    stored = (kiosk.amount_presets if kiosk is not None else None) or []
    rows = [
        {"label": str(item.get("label", "")), "amount": _euros(item.get("amount_minor"))}
        for item in stored if isinstance(item, dict)
    ]
    rows += [{"label": "", "amount": ""}] * (kiosks.MAX_PRESETS - len(rows))
    return rows[: kiosks.MAX_PRESETS]


def _kiosk_form_context(session, ctx, kiosk, location, **extra) -> dict:
    base = {
        "kiosk": kiosk, "location": location, "presets": _preset_rows(kiosk),
        "values": {
            "name": kiosk.name if kiosk else "",
            "amount_mode": (kiosk.amount_mode if kiosk else "customer"),
            "fixed_amount": _euros(kiosk.fixed_amount_minor if kiosk else None),
            "fixed_label": (kiosk.fixed_label or "") if kiosk else "",
            "max_amount": _euros(kiosk.max_amount_minor if kiosk else None),
            "background_scene": (kiosk.background_scene or "") if kiosk else "",
        },
        "has_background": bool(kiosk and kiosk.background_image),
        "scene_labels": kiosks.SCENE_LABELS,
    }
    base.update(extra)
    return base


def _amounts_from_form(form) -> "kiosks.AmountSettings":
    # The page draws six rows. A forged seventh is refused, not silently dropped.
    for key in form.keys():
        if key.startswith("preset_"):
            index = str(key).rsplit("_", 1)[-1]
            if index.isdigit() and int(index) > kiosks.MAX_PRESETS:
                raise kiosks.KioskError(f"A kiosk can hold {kiosks.MAX_PRESETS} presets.")
    return kiosks.parse_amount_settings(
        amount_mode=form.get("amount_mode", "customer"),
        fixed_amount=form.get("fixed_amount", ""),
        fixed_label=form.get("fixed_label", ""),
        max_amount=form.get("max_amount", ""),
        preset_labels=[form.get(f"preset_label_{i}", "") for i in range(1, kiosks.MAX_PRESETS + 1)],
        preset_amounts=[form.get(f"preset_amount_{i}", "") for i in range(1, kiosks.MAX_PRESETS + 1)],
    )


async def _read_upload(upload) -> tuple[bytes, str]:
    if upload is None or isinstance(upload, str) or not hasattr(upload, "read"):
        return b"", ""
    raw = await upload.read()
    filename = str(getattr(upload, "filename", "") or "")
    return raw, filename


async def _upload_bytes(form) -> tuple[bytes, str]:
    return await _read_upload(form.get("background"))


@router.get("/locations/{location_id}/kiosks/new")
async def kiosk_new(
    request: Request, location_id: str, ctx: Ctx = Depends(dashboard_ctx),
    session: AsyncSession = Depends(get_session),
):
    location = await access.get_location(session, ctx, location_id)
    access.require(ctx, "owner", "manager")
    return render(
        request, "dash/kiosk_new.html", ctx, location=location, error=None,
        kiosk=None, secret=None, presets=_preset_rows(None),
        values={"name": "", "amount_mode": "customer", "fixed_amount": "",
                "fixed_label": "", "max_amount": "", "background_scene": ""},
    )


@router.post("/locations/{location_id}/kiosks/new")
async def kiosk_create(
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
        return templates.TemplateResponse(
            request, "dash/kiosk_new.html",
            {"settings": get_settings(), "ctx": ctx, "csrf": csrf, "user": ctx.user,
             "location": location, "error": message, "kiosk": None, "secret": None,
             "presets": _preset_rows_from_form(form),
             "values": {key: str(form.get(key, "")) for key in
                        ("name", "amount_mode", "fixed_amount", "fixed_label", "max_amount",
                         "background_scene")}},
            status_code=400,
        )

    try:
        amounts = _amounts_from_form(form)
        scene = kiosks.parse_scene(form.get("background_scene"))
        picture, picture_name = await _upload_bytes(form)
        if picture or picture_name:
            if not picture:
                raise kiosks.KioskError("Choose an image file.")
            screen.check_filename(picture_name, screen.TYPE_ERROR)
        kiosk, secret = await kiosks.enrol(
            session, ctx, location_id=location.id, name=name, amounts=amounts,
            background=picture or None, scene=scene,
        )
    except (kiosks.KioskError, screen.ImageError) as exc:
        return failed(str(exc))
    return templates.TemplateResponse(
        request, "dash/kiosk_new.html",
        {"settings": get_settings(), "ctx": ctx, "csrf": csrf, "user": ctx.user,
         "location": location, "error": None, "kiosk": kiosk, "secret": secret},
    )


@router.get("/kiosks/{kiosk_id}")
async def kiosk_detail(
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
            "can_manage": ctx.role in {"owner", "manager"},
            "error": None,
        },
    )


def _preset_rows_from_form(form) -> list[dict]:
    return [
        {"label": str(form.get(f"preset_label_{i}", "")),
         "amount": str(form.get(f"preset_amount_{i}", ""))}
        for i in range(1, kiosks.MAX_PRESETS + 1)
    ]


@router.post("/kiosks/{kiosk_id}/settings")
async def kiosk_settings(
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
        return render(
            request, "dash/kiosk.html", ctx, status_code=400, error=message,
            can_manage=True, mark=None,
            **_kiosk_form_context(session, ctx, kiosk, location),
        )

    # Both checks run before the row changes, so a bad form leaves it as it was.
    try:
        values = _amounts_from_form(form)
        # A form without the field leaves the stored scene alone.
        scene = kiosks.parse_scene(form.get("background_scene")) if "background_scene" in form else None
    except kiosks.KioskError as exc:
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
    return RedirectResponse(f"/app/kiosks/{kiosk.id}", status_code=303)


@router.post("/kiosks/{kiosk_id}/background/remove")
async def kiosk_background_remove(
    request: Request, kiosk_id: str, csrf: str = Form(""),
    ctx: Ctx = Depends(dashboard_ctx), session: AsyncSession = Depends(get_session),
):
    _csrf(request, csrf)
    access.require(ctx, "owner", "manager")
    kiosk = await access.get_kiosk(session, ctx, kiosk_id)
    if kiosks.clear_background(kiosk):
        await audit.write(
            session, organisation_id=ctx.org_id, actor_user_id=ctx.user.id,
            action="kiosk.background_removed", target=kiosk.name,
        )
        await session.commit()
    return RedirectResponse(f"/app/kiosks/{kiosk.id}", status_code=303)


@router.post("/kiosks/{kiosk_id}/rotate")
async def kiosk_rotate(
    request: Request, kiosk_id: str, csrf: str = Form(""),
    ctx: Ctx = Depends(dashboard_ctx), session: AsyncSession = Depends(get_session),
):
    """A new secret in place. The old one stops working as soon as this commits."""
    _csrf(request, csrf)
    access.require(ctx, "owner", "manager")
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
    _csrf(request, csrf)
    access.require(ctx, "owner", "manager")
    if action not in {"disable", "revoke"}:
        raise access.not_found()
    try:
        kiosk = await kiosks.set_status(
            session, ctx, kiosk_id, "disabled" if action == "disable" else "revoked"
        )
    except kiosks.KioskError:
        return RedirectResponse(f"/app/kiosks/{kiosk_id}", status_code=303)
    return RedirectResponse(f"/app/kiosks/{kiosk.id}", status_code=303)


# ------------------------------------------------------------------ settings
MAX_ORG_NAME = 120
# A location address is text. The page that carries it also shows the payment
# address of the kiosk, and the longest one measured is 245 bytes (NFR-02), so
# the same cap is used here. The column itself holds 200 characters.
MAX_ADDRESS_CHARS = 200
MAX_ADDRESS_BYTES = 245


async def _settings_context(session: AsyncSession, ctx: Ctx) -> dict:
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
    base = get_settings().app_base_url.rstrip("/")
    return {
        "key": key, "locations": locations, "members": members,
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
    request: Request, ctx: Ctx = Depends(dashboard_ctx),
    session: AsyncSession = Depends(get_session),
):
    return render(request, "dash/settings.html", ctx, **await _settings_context(session, ctx))


@router.post("/settings/close")
async def close_shop(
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
    request: Request, csrf: str = Form(""), user: User = Depends(require_user),
    data=Depends(get_session_data), session: AsyncSession = Depends(get_session),
):
    """The owner brings the shop back after a close. The closed page links here."""
    sessions.require_csrf(data, csrf)
    ctx = await access.resolve(
        session, user, data.organisation_id if data else None, allow_closed=True
    )
    access.require(ctx, "owner")
    await orgs.reopen_shop(session, ctx)
    return RedirectResponse("/app/settings", status_code=303)


@router.post("/settings/name")
async def rename_organisation(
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
    if name != ctx.organisation.name:
        ctx.organisation.name = name
        await audit.write(
            session, organisation_id=ctx.org_id, actor_user_id=ctx.user.id,
            action="org.renamed", target=name,
        )
        await session.commit()
    return RedirectResponse("/app/settings", status_code=303)


@router.post("/settings/logo")
async def upload_logo(
    request: Request, ctx: Ctx = Depends(dashboard_ctx),
    session: AsyncSession = Depends(get_session),
):
    """The company logo shown on the kiosk header. Owner only."""
    form = await request.form()
    _csrf(request, form.get("csrf", ""))
    access.require(ctx, "owner")
    upload = form.get("logo")
    raw, filename = await _read_upload(upload)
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
    return RedirectResponse("/app/settings", status_code=303)


@router.post("/settings/logo/remove")
async def remove_logo(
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
    return RedirectResponse("/app/settings", status_code=303)


# ------------------------------------------------------------------ public key
@router.get("/public-key")
async def public_key(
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
    return {"rows": rows, "scope": scope, "locations_all": locations_all}


@router.get("/users")
async def users(
    request: Request, ctx: Ctx = Depends(dashboard_ctx),
    session: AsyncSession = Depends(get_session),
):
    access.require(ctx, "owner")
    return render(
        request, "dash/users.html", ctx, invite_link=None, error=None,
        **await _users_context(session, ctx),
    )


@router.post("/users/invite")
async def invite_user(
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


@router.post("/users/{membership_id}/role")
async def change_role(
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
    return RedirectResponse("/app/users", status_code=303)


@router.post("/users/{membership_id}/deactivate")
async def deactivate_user(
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
    return RedirectResponse("/app/users", status_code=303)


# ------------------------------------------------------------------ audit and profile
@router.get("/audit")
async def audit_log(
    request: Request, ctx: Ctx = Depends(dashboard_ctx),
    session: AsyncSession = Depends(get_session),
):
    access.require(ctx, "owner")
    rows = (
        await session.execute(
            select(AuditLog, User.email)
            .outerjoin(User, User.id == AuditLog.actor_user_id)
            .where(AuditLog.organisation_id == ctx.org_id)
            .order_by(AuditLog.created_at.desc())
            .limit(300)
        )
    ).all()
    return render(request, "dash/audit.html", ctx, rows=rows)


@router.get("/me")
async def profile(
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
