"""The kiosk: connect, show a code, poll its status (FR-01 to FR-04)."""

import hashlib
import io
import time
from typing import Any

import segno
from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from ..db import get_session
from ..ids import constant_time_eq, signed
from ..models import Kiosk, Organisation, PaymentRequest
from ..security import limits
from ..security.ip import client_address
from ..security import payload as payload_mod
from ..services import events, kiosk_context, kiosks, payments, totp_auth
from ..settings import get_settings
from ..templating import templates

router = APIRouter()


class ConnectBody(BaseModel):
    """Request body for the kiosk connect step. Unknown fields are rejected."""
    model_config = ConfigDict(extra="forbid")
    kiosk_id: str = Field(min_length=4, max_length=16)
    secret: str = Field(min_length=8, max_length=80)


class CodeBody(BaseModel):
    """Request body for issuing a code at the kiosk. Unknown fields are rejected."""
    model_config = ConfigDict(extra="forbid")
    amount_minor: int = Field(gt=0, le=99_999_999)
    currency: str = Field(min_length=3, max_length=3, pattern="^[A-Z]{3}$")
    description: str | None = Field(default=None, max_length=80)
    # Retry safety: the screen sends one key per issue attempt, so a
    # double tap or a retried request returns the same code instead
    # of a second live one. Also accepted as an Idempotency-Key
    # header. confirm_duplicate is the customer's explicit yes after
    # the duplicate-live-context warning.
    idempotency_key: str | None = Field(default=None, min_length=8, max_length=128)
    confirm_duplicate: bool = False
    # No type or length limit here on purpose: a number, a list or a very
    # long string must reach the service, which answers the plain 400
    # {"error": ..., "field": "context_value"} the kiosk screen can show,
    # not a pydantic 422 it cannot. When no context is configured (or the
    # flag is off) the service discards whatever was supplied.
    context_value: Any = None


@router.get("/kiosk")
async def connect_page(request: Request):
    """The connect page: the kiosk enters its id and secret here."""
    return templates.TemplateResponse(request, "kiosk/connect.html", {"settings": get_settings()})


@router.post("/kiosk/connect")
async def connect(request: Request, body: ConnectBody, session: AsyncSession = Depends(get_session)):
    """Validate the credential. The browser keeps it in sessionStorage, not a cookie."""
    auth = await kiosks.authenticate(session, f"Kiosk {body.kiosk_id}:{body.secret}")
    if auth is None:
        # Only failures are counted: a correct kiosk that issues many codes must
        # not be locked out by its own successful authentication.
        if not limits.allow_ip("kiosk_auth", client_address(request)):
            return JSONResponse({"ok": False, "error": "Too many attempts."}, status_code=429)
        await events.log(session, type=events.KIOSK_AUTH_FAILED,
                         source_address=client_address(request),
                         secret=get_settings().session_secret)
        await session.commit()
        return JSONResponse({"ok": False, "error": "Kiosk ID or sign-in code is not correct."}, status_code=401)
    if auth.kiosk.status != "active":
        await events.log(
            session, type=events.KIOSK_DISABLED, organisation_id=auth.kiosk.organisation_id,
            kiosk_id_verified=auth.kiosk.id, source_address=client_address(request),
            secret=get_settings().session_secret,
        )
        await session.commit()
        return JSONResponse({"ok": False, "error": "This kiosk is not active."}, status_code=403)
    if not await totp_auth.organisation_ready(
        session, auth.organisation.id, get_settings()
    ):
        # The first kiosk is created before the owner finishes mandatory
        # TOTP setup. Do not open the payment screen until setup is done.
        return JSONResponse(
            {"ok": False, "error": totp_auth.SETUP_INCOMPLETE, "setup_incomplete": True},
            status_code=403,
        )

    await session.commit()
    # On success the page gets the names to show in the header.
    return JSONResponse(
        {"ok": True, "kiosk_name": auth.kiosk.name, "organisation": auth.organisation.name,
         "location": auth.location.name}
    )


@router.get("/kiosk/screen")
async def screen(request: Request):
    """The kiosk screen shell. kiosk.js fills it from /kiosk/api/me and issues codes."""
    return templates.TemplateResponse(request, "kiosk/screen.html", {"settings": get_settings()})


async def _auth_or_error(request: Request, session: AsyncSession):
    # Every kiosk API call carries the kiosk credential in the Authorization header.
    # Returns (auth, None) on success, or (None, JSON error response) on failure.
    auth = await kiosks.authenticate(session, request.headers.get("Authorization"))
    if auth is None:
        # Failures only: a working kiosk polling every second must never
        # spend this budget, only wrong credentials do.
        if not limits.allow_ip("kiosk_auth", client_address(request)):
            return None, JSONResponse({"error": "Too many attempts."}, status_code=429)
        return None, JSONResponse({"error": "Not authenticated."}, status_code=401)
    if auth.seen_updated:
        # Persist the throttled heartbeat now; several handlers below return
        # without committing, and an uncommitted last_seen_at is lost.
        await session.commit()
    if not await totp_auth.organisation_ready(
        session, auth.organisation.id, get_settings()
    ):
        # No kiosk API call may issue or keep showing a code while the
        # organisation has no owner who finished mandatory TOTP setup.
        return None, JSONResponse(
            {"error": totp_auth.SETUP_INCOMPLETE, "setup_incomplete": True},
            status_code=403,
        )
    return auth, None


@router.get("/kiosk/api/me")
async def me(request: Request, session: AsyncSession = Depends(get_session)):
    """Who this kiosk is, and the idle heartbeat.

    A kiosk that is not active answers 403 with its status, so the screen can
    take itself out of service on the next refresh instead of offering amounts
    it cannot charge. The heartbeat above still records that it was seen.
    """
    auth, error = await _auth_or_error(request, session)
    if error:
        return error
    kiosk = auth.kiosk
    if kiosk.status != "active":
        return JSONResponse(
            {"error": "This kiosk is not active.", "status": kiosk.status},
            status_code=403,
        )
    return JSONResponse(
        {
            "kiosk": kiosk.name, "organisation": auth.organisation.name,
            "location": auth.location.name, "status": kiosk.status,
            # what this screen shows and charges (FR-25)
            "amount_mode": kiosk.amount_mode,
            "fixed_amount_minor": kiosk.fixed_amount_minor,
            "fixed_label": kiosk.fixed_label,
            "max_amount_minor": kiosks.effective_max_amount_minor(kiosk),
            "allow_custom_amount": bool(kiosk.allow_custom_amount),
            "presets": kiosk.amount_presets or [],
            "background_scene": kiosk.background_scene,
            "background_url": kiosks.scene_url(kiosk),
            "logo_url": _logo_url(auth.organisation),
            # what the customer enters before a code is issued (FR-32).
            # With FEATURE_KIOSK_CONTEXT=false this reports "none".
            **kiosk_context.config_for_kiosk(
                kiosk, enabled=get_settings().feature_kiosk_context
            ),
        }
    )


@router.post("/kiosk/api/codes")
async def create_code(
    request: Request, body: CodeBody, session: AsyncSession = Depends(get_session),
):
    # Issue one signed payment code for the kiosk; retries with the same key return it.
    settings = get_settings()
    auth, error = await _auth_or_error(request, session)
    if error:
        return error

    if auth.kiosk.status != "active":
        await events.log(
            session,
            type=events.KIOSK_REVOKED if auth.kiosk.status == "revoked" else events.KIOSK_DISABLED,
            organisation_id=auth.kiosk.organisation_id, kiosk_id_verified=auth.kiosk.id,
            source_address=client_address(request), secret=settings.session_secret,
        )
        await session.commit()
        return JSONResponse({"error": "This kiosk is not active."}, status_code=403)

    if not limits.allow("kiosk_codes", auth.kiosk.id):
        await events.log(session, type=events.RATE_LIMITED,
                         organisation_id=auth.kiosk.organisation_id,
                         kiosk_id_verified=auth.kiosk.id, source_address=client_address(request),
                         secret=settings.session_secret)
        await session.commit()
        return JSONResponse({"error": "Too many codes. Wait a minute."}, status_code=429)

    kiosk = auth.kiosk
    if kiosk.amount_mode == "fixed":
        # The shop set one price. A kiosk page cannot ask for another.
        if body.amount_minor != kiosk.fixed_amount_minor:
            return JSONResponse(
                {"error": "This kiosk charges a fixed amount."}, status_code=409
            )
        description = kiosk.fixed_label
    else:
        preset_amounts = {
            int(preset.get("amount_minor"))
            for preset in (kiosk.amount_presets or [])
            if isinstance(preset, dict) and preset.get("amount_minor") is not None
        }
        if not kiosk.allow_custom_amount and body.amount_minor not in preset_amounts:
            # Preset-only kiosk: a tampered request for any other amount is
            # refused before a payment row or QR code is made.
            return JSONResponse(
                {"error": "This kiosk only accepts the amounts shown."},
                status_code=409,
            )
        # An explicit kiosk ceiling always applies. Without one, a typed
        # amount that is not a configured price button stops at the default
        # cap (1000.00 EUR), so a tampered request cannot issue a giant code.
        if kiosk.max_amount_minor is not None and body.amount_minor > kiosk.max_amount_minor:
            return JSONResponse(
                {"error": "The amount is above the maximum for this kiosk."}, status_code=409
            )
        if (
            body.amount_minor not in preset_amounts
            and body.amount_minor > kiosks.effective_max_amount_minor(kiosk)
        ):
            return JSONResponse(
                {"error": "The amount is above the maximum for this kiosk."}, status_code=409
            )
        description = (body.description or "").strip()

    idempotency_key = body.idempotency_key or request.headers.get(
        "Idempotency-Key"
    )
    if idempotency_key is not None and not 8 <= len(idempotency_key) <= 128:
        return JSONResponse(
            {"error": "The idempotency key is not valid."}, status_code=400
        )
    try:
        issued = await payments.issue(
            session, auth, amount_minor=body.amount_minor, currency=body.currency,
            description=description, settings=settings,
            context_value=body.context_value,
            idempotency_key=idempotency_key,
            confirm_duplicate=body.confirm_duplicate,
        )
    except payments.DuplicateLiveError as exc:
        # Warning, not a dead end: the screen asks the customer and
        # retries with confirm_duplicate and the same idempotency key.
        return JSONResponse(
            {
                "error": str(exc),
                "duplicate_live": True,
                "existing_ref": exc.existing_ref,
                "existing_status": exc.existing_status,
            },
            status_code=409,
        )
    except kiosk_context.ContextError as exc:
        # Missing or invalid context: a plain 400 the screen can show next
        # to the field, and no payment row was written.
        return JSONResponse(
            {"error": str(exc), "field": "context_value"}, status_code=400
        )
    except payments.IssueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=409)

    token = signed(settings.session_secret, "qr", issued.request.id)
    return JSONResponse(
        {
            "request_id": issued.request.id,
            "ref": issued.request.ref,
            "address": issued.address,
            "amount_minor": issued.request.amount_minor,
            "currency": issued.request.currency,
            "description": issued.request.description,
            "expires_at": int(issued.request.expires_at.timestamp()),
            "replayed": issued.replayed,
            "qr_svg_url": f"/kiosk/qr/{issued.request.id}.svg?t={token}",
            **_context_fields(issued.request),
        }
    )


def _context_fields(row: PaymentRequest) -> dict:
    """The snapshot as the kiosk screen shows it, large, next to the code."""
    return {
        "context_type": row.context_type,
        "context_label": row.context_label,
        "context_value": row.context_value,
        "context_display_value": kiosk_context.row_display_value(row) or None,
        "context_display": kiosk_context.row_display(row),
    }


@router.get("/kiosk/api/codes/{request_id}/status")
async def code_status(
    request: Request, request_id: str, session: AsyncSession = Depends(get_session),
):
    # Poll one code: its live status, seconds left and context snapshot.
    auth, error = await _auth_or_error(request, session)
    if error:
        return error
    if auth.kiosk.status != "active":
        return JSONResponse(
            {"error": "This kiosk is not active.", "status": auth.kiosk.status},
            status_code=403,
        )
    row = (
        await session.execute(
            select(PaymentRequest).where(
                PaymentRequest.id == request_id,
                PaymentRequest.kiosk_id == auth.kiosk.id,
            )
        )
    ).scalar_one_or_none()
    if row is None:
        return JSONResponse({"error": "Not found."}, status_code=404)
    remaining = max(0, int(row.expires_at.timestamp()) - int(time.time()))
    status = row.status
    if row.cancelled_at is not None or (
        status == "expired" and row.scanned_at is not None
    ):
        # Cancelled on the phone ("This is not mine") or by Back on
        # this kiosk. Say so distinctly: the screen must show
        # cancelled, not offer Try again with the same (wrong) details.
        status = "cancelled"
    elif (
        status in ("scanned", "paying")
        and row.session_expires_at is not None
        and int(row.session_expires_at.timestamp()) <= int(time.time())
    ):
        # The phone session ran out without paying. This is terminal:
        # without it the screen would sit on "Code scanned" forever,
        # plate up, for a payment that can never complete. A scanned or
        # paying code whose session is still live is not expired: its
        # payment session outlives the QR window.
        status = "session-timeout"
    elif status == "issued" and remaining == 0:
        # Nobody scanned it in time. Flip the row once and record the expiry,
        # so the security log shows an unused code that ran out.
        flipped = (
            await session.execute(
                update(PaymentRequest)
                .where(PaymentRequest.id == row.id, PaymentRequest.status == "issued")
                .values(status="expired")
                .execution_options(synchronize_session=False)
            )
        ).rowcount
        if flipped:
            await events.log(
                session, type=events.CODE_EXPIRED,
                organisation_id=row.organisation_id,
                kiosk_id_verified=row.kiosk_id,
                source_address=client_address(request),
                secret=get_settings().session_secret,
            )
            await session.commit()
        status = "expired"
    if status in ("cancelled", "session-timeout"):
        # Terminal and not paid: the plate/order leaves with the code.
        # The poll must not hand it back to the screen to redisplay.
        context = {
            "context_type": None, "context_label": None, "context_value": None,
            "context_display_value": None, "context_display": None,
        }
    else:
        # so the paid screen can keep showing which car/order was paid
        context = _context_fields(row)
    return JSONResponse(
        {
            "status": status, "remaining_seconds": remaining, "ref": row.ref,
            **context,
        }
    )


@router.post("/kiosk/api/codes/{request_id}/cancel")
async def cancel_code(
    request: Request, request_id: str, session: AsyncSession = Depends(get_session),
):
    """Back on the kiosk screen: cancel this kiosk's live code for real.

    Authenticated with the kiosk credential and scoped to its own
    codes. Cancelling an unscanned or scanned-but-unpaid code kills
    it at once, so the old QR/session can never be paid after the
    screen clears. A payment that already claimed the code answers
    409 already-started and the screen must keep showing it; paid and
    declined answer their final state. Repeat cancels are idempotent.
    """
    auth, error = await _auth_or_error(request, session)
    if error:
        return error
    if auth.kiosk.status != "active":
        return JSONResponse(
            {"error": "This kiosk is not active.", "status": auth.kiosk.status},
            status_code=403,
        )
    outcome = await payments.cancel_by_kiosk(session, auth, request_id)
    if outcome.kind == "unknown":
        return JSONResponse({"error": "Not found."}, status_code=404)
    if outcome.kind in ("cancelled", "already-cancelled"):
        if outcome.kind == "cancelled":
            await events.log(
                session, type=events.KIOSK_CANCELLED,
                organisation_id=auth.kiosk.organisation_id,
                kiosk_id_verified=auth.kiosk.id,
                source_address=client_address(request),
                secret=get_settings().session_secret,
            )
            await session.commit()
        return JSONResponse(
            {"ok": True, "status": "cancelled",
             "already": outcome.kind == "already-cancelled"}
        )
    if outcome.kind == "already-started":
        return JSONResponse(
            {"ok": False, "status": "paying",
             "error": "This payment has already started. Do not pay again."},
            status_code=409,
        )
    status = {
        "already-paid": "paid",
        "already-declined": "declined",
        "session-timeout": "session-timeout",
        "expired": "expired",
    }.get(outcome.kind, outcome.kind)
    return JSONResponse({"ok": False, "status": status}, status_code=409)


@router.get("/kiosk/{kiosk_id}/background")
async def background(
    request: Request, kiosk_id: str, session: AsyncSession = Depends(get_session),
):
    """The screen picture of one kiosk. Bytes from the row, cached by ETag.

    No listing and no identifier guessing: a kiosk without a picture answers
    404, and the bytes carry a hash so a browser can reuse them.
    """
    kiosk = await session.get(Kiosk, kiosk_id)
    if kiosk is None or not kiosk.background_image:
        return Response(status_code=404)
    etag = '"' + hashlib.sha256(kiosk.background_image).hexdigest()[:32] + '"'
    headers = {
        "Cache-Control": "public, max-age=600",
        "ETag": etag,
        "X-Content-Type-Options": "nosniff",
    }
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers=headers)
    return Response(
        content=kiosk.background_image,
        media_type=kiosk.background_mime or "image/webp",
        headers=headers,
    )


def _logo_url(org: Organisation) -> str | None:
    """The logo address, versioned so a new upload shows at once."""
    if not org.logo_image:
        return None
    version = int(org.logo_updated_at.timestamp()) if org.logo_updated_at else 0
    return f"/org/{org.id}/logo?v={version}"


@router.get("/org/{organisation_id}/logo")
async def organisation_logo(
    request: Request, organisation_id: str, session: AsyncSession = Depends(get_session),
):
    """The company logo of one organisation, cached by ETag.

    The kiosk header shows it in an image tag, which cannot send the kiosk
    credential, so this route is public. A logo is not a secret.
    """
    org = await session.get(Organisation, organisation_id)
    if org is None or not org.logo_image:
        return Response(status_code=404)
    etag = '"' + hashlib.sha256(org.logo_image).hexdigest()[:32] + '"'
    headers = {
        "Cache-Control": "public, max-age=600",
        "ETag": etag,
        "X-Content-Type-Options": "nosniff",
    }
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers=headers)
    return Response(
        content=org.logo_image,
        media_type=org.logo_mime or "image/webp",
        headers=headers,
    )


# A QR image is a live payment address. It must never sit in a browser or
# proxy cache where it could be redisplayed after the code dies.
_QR_HEADERS = {"Cache-Control": "no-store, private", "Pragma": "no-cache"}


@router.get("/kiosk/qr/{request_id}.svg")
async def qr_svg(
    request: Request, request_id: str, t: str = "", session: AsyncSession = Depends(get_session),
):
    """The QR image for one code, only while that code can still be scanned.

    The signed link expires with the code: once the window passes, or the code
    leaves "issued" (scanned, paying, paid, declined, expired), the image is
    gone (410) instead of redisplaying a dead or already-claimed address.
    """
    settings = get_settings()
    expected = signed(settings.session_secret, "qr", request_id)
    if not t or not constant_time_eq(expected, t):
        return Response(status_code=404, headers=_QR_HEADERS)
    row = (
        await session.execute(select(PaymentRequest).where(PaymentRequest.id == request_id))
    ).scalar_one_or_none()
    if row is None or row.signature is None:
        return Response(status_code=404, headers=_QR_HEADERS)
    if row.status != "issued" or int(row.expires_at.timestamp()) <= int(time.time()):
        return Response(status_code=410, headers=_QR_HEADERS)

    payload = payload_mod.build(
        org_id=row.organisation_id, kiosk_id=row.kiosk_id, amount_minor=row.amount_minor,
        currency=row.currency, iat=int(row.issued_at.timestamp()),
        exp=int(row.expires_at.timestamp()), nonce=row.nonce, key_id=row.key_id,
    )
    address = payments.address_for(settings.app_base_url, payload, row.signature)
    # Carry the kiosk screen language to the phone as an unsigned display
    # hint only: the signed payload above is unchanged, the hint is
    # validated to lt/en here, and it can change nothing but words.
    if request.query_params.get("lang") == "lt":
        address = f"{address}?lang=lt"

    qr = segno.make(address, error="m")
    if qr.version > 15:
        return Response(status_code=500, headers=_QR_HEADERS)
    buffer = io.BytesIO()
    qr.save(buffer, kind="svg", scale=6, border=2, dark="#14181c", light="#ffffff")
    return HTMLResponse(
        buffer.getvalue().decode(), media_type="image/svg+xml", headers=_QR_HEADERS
    )
