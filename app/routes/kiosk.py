"""The kiosk: connect, show a code, poll its status (FR-01 to FR-04)."""

import hashlib
import io
import time

import segno
from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..db import get_session
from ..ids import constant_time_eq, signed
from ..models import Kiosk, Organisation, PaymentRequest
from ..security import limits
from ..security import payload as payload_mod
from ..services import events, kiosks, payments
from ..settings import get_settings
from ..templating import templates

router = APIRouter()


def _ip(request: Request) -> str:
    return request.client.host if request.client else "0.0.0.0"


class ConnectBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kiosk_id: str = Field(min_length=4, max_length=16)
    secret: str = Field(min_length=8, max_length=80)


class CodeBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    amount_minor: int = Field(gt=0, le=99_999_999)
    currency: str = Field(min_length=3, max_length=3, pattern="^[A-Z]{3}$")
    description: str | None = Field(default=None, max_length=80)


@router.get("/kiosk")
async def connect_page(request: Request):
    return templates.TemplateResponse(request, "kiosk/connect.html", {"settings": get_settings()})


@router.post("/kiosk/connect")
async def connect(request: Request, body: ConnectBody, session: AsyncSession = Depends(get_session)):
    """Validate the credential. The browser keeps it in sessionStorage, not a cookie."""
    auth = await kiosks.authenticate(session, f"Kiosk {body.kiosk_id}:{body.secret}")
    if auth is None:
        # Only failures are counted: a correct kiosk that issues many codes must
        # not be locked out by its own successful authentication.
        if not limits.allow("kiosk_auth", _ip(request)):
            return JSONResponse({"ok": False, "error": "Too many attempts."}, status_code=429)
        await events.log(session, type=events.KIOSK_AUTH_FAILED, source_ip=_ip(request))
        await session.commit()
        return JSONResponse({"ok": False, "error": "Kiosk ID or secret is not correct."}, status_code=401)
    if auth.kiosk.status != "active":
        await events.log(
            session, type=events.KIOSK_DISABLED, organisation_id=auth.kiosk.organisation_id,
            kiosk_id_verified=auth.kiosk.id, source_ip=_ip(request),
        )
        await session.commit()
        return JSONResponse({"ok": False, "error": "This kiosk is not active."}, status_code=403)

    await session.commit()
    return JSONResponse(
        {"ok": True, "kiosk_name": auth.kiosk.name, "organisation": auth.organisation.name,
         "location": auth.location.name}
    )


@router.get("/kiosk/screen")
async def screen(request: Request):
    return templates.TemplateResponse(request, "kiosk/screen.html", {"settings": get_settings()})


async def _auth_or_error(request: Request, session: AsyncSession):
    auth = await kiosks.authenticate(session, request.headers.get("Authorization"))
    if auth is None:
        if not limits.allow("kiosk_auth", _ip(request)):
            return None, JSONResponse({"error": "Too many attempts."}, status_code=429)
        return None, JSONResponse({"error": "Not authenticated."}, status_code=401)
    return auth, None


@router.get("/kiosk/api/me")
async def me(request: Request, session: AsyncSession = Depends(get_session)):
    auth, error = await _auth_or_error(request, session)
    if error:
        return error
    kiosk = auth.kiosk
    return JSONResponse(
        {
            "kiosk": kiosk.name, "organisation": auth.organisation.name,
            "location": auth.location.name, "status": kiosk.status,
            # what this screen shows and charges (FR-25)
            "amount_mode": kiosk.amount_mode,
            "fixed_amount_minor": kiosk.fixed_amount_minor,
            "fixed_label": kiosk.fixed_label,
            "max_amount_minor": kiosk.max_amount_minor,
            "presets": kiosk.amount_presets or [],
            "background_scene": kiosk.background_scene,
            "background_url": kiosks.scene_url(kiosk),
            "logo_url": _logo_url(auth.organisation),
        }
    )


@router.post("/kiosk/api/codes")
async def create_code(
    request: Request, body: CodeBody, session: AsyncSession = Depends(get_session),
):
    settings = get_settings()
    auth, error = await _auth_or_error(request, session)
    if error:
        return error

    if auth.kiosk.status != "active":
        await events.log(
            session,
            type=events.KIOSK_REVOKED if auth.kiosk.status == "revoked" else events.KIOSK_DISABLED,
            organisation_id=auth.kiosk.organisation_id, kiosk_id_verified=auth.kiosk.id,
            source_ip=_ip(request),
        )
        await session.commit()
        return JSONResponse({"error": "This kiosk is not active."}, status_code=403)

    if not limits.allow("kiosk_codes", auth.kiosk.id):
        await events.log(session, type=events.RATE_LIMITED,
                         organisation_id=auth.kiosk.organisation_id,
                         kiosk_id_verified=auth.kiosk.id, source_ip=_ip(request))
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
        if kiosk.max_amount_minor is not None and body.amount_minor > kiosk.max_amount_minor:
            return JSONResponse(
                {"error": "The amount is above the maximum for this kiosk."}, status_code=409
            )
        description = body.description

    try:
        issued = await payments.issue(
            session, auth, amount_minor=body.amount_minor, currency=body.currency,
            description=description, settings=settings,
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
            "qr_svg_url": f"/kiosk/qr/{issued.request.id}.svg?t={token}",
        }
    )


@router.get("/kiosk/api/codes/{request_id}/status")
async def code_status(
    request: Request, request_id: str, session: AsyncSession = Depends(get_session),
):
    auth, error = await _auth_or_error(request, session)
    if error:
        return error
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
    return JSONResponse({"status": row.status, "remaining_seconds": remaining, "ref": row.ref})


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


@router.get("/kiosk/qr/{request_id}.svg")
async def qr_svg(
    request: Request, request_id: str, t: str = "", session: AsyncSession = Depends(get_session),
):
    settings = get_settings()
    expected = signed(settings.session_secret, "qr", request_id)
    if not t or not constant_time_eq(expected, t):
        return Response(status_code=404)
    row = (
        await session.execute(select(PaymentRequest).where(PaymentRequest.id == request_id))
    ).scalar_one_or_none()
    if row is None:
        return Response(status_code=404)

    if row.signature is None:
        return Response(status_code=404)

    payload = payload_mod.build(
        org_id=row.organisation_id, kiosk_id=row.kiosk_id, amount_minor=row.amount_minor,
        currency=row.currency, iat=int(row.issued_at.timestamp()),
        exp=int(row.expires_at.timestamp()), nonce=row.nonce, key_id=row.key_id,
    )
    address = payments.address_for(settings.app_base_url, payload, row.signature)

    qr = segno.make(address, error="m")
    if qr.version > 15:
        return Response(status_code=500)
    buffer = io.BytesIO()
    qr.save(buffer, kind="svg", scale=6, border=2, dark="#14181c", light="#ffffff")
    return HTMLResponse(buffer.getvalue().decode(), media_type="image/svg+xml")
