"""The customer side: open a payment address, pay once, see the result.

The address is ``/pay/<payload>.<signature>``. The old ``/p/`` paths stay as
aliases so earlier links and the thesis evidence still resolve. The signature is
checked on the server before this page trusts a single field, and the form
carries the same address in an URL fragment so the browser can check it again
with the Web Crypto API without a server call.
"""

import json
from urllib.parse import quote

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..db import get_session
from ..ids import result_token, result_token_valid
from ..models import Kiosk, Location, Organisation, SigningKey, Transaction
from ..security import keys, limits
from ..services import payments
from ..settings import get_settings
from ..templating import templates

router = APIRouter()

REFUSAL_COPY = {
    "expired": ("The code has expired.", "Ask the staff for a new code."),
    "used": ("This code has already been used.", "Ask the staff for a new code."),
    "bad-signature": ("This code is not genuine.", "Do not pay. Tell the staff."),
    "changed": ("This code was changed.", "Do not pay. Tell the staff."),
    "inactive": ("This code is no longer valid.", "Ask the staff for a new code."),
    "closed": ("This shop is closed.", "Do not pay. Ask the staff or the shop owner."),
    "unknown": ("This code is not recognised.", "Ask the staff for a new code."),
}


def refusal(request: Request, reason: str) -> HTMLResponse:
    line1, line2 = REFUSAL_COPY[reason]
    template = "public/expired.html" if reason == "expired" else "public/refused.html"
    context = {"settings": get_settings(), "reason": reason}
    if template != "public/expired.html":
        context.update({"line1": line1, "line2": line2})
    response = templates.TemplateResponse(
        request, template, context, status_code=200,
    )
    response.headers["X-Refusal-Reason"] = reason
    return response


def _ip(request: Request) -> str:
    return request.client.host if request.client else "0.0.0.0"


async def _key_map(session: AsyncSession, organisation_id: str) -> str:
    rows = (
        await session.execute(
            select(SigningKey).where(
                SigningKey.organisation_id == organisation_id,
                SigningKey.retired_at.is_(None),
            )
        )
    ).scalars()
    return json.dumps({row.key_id: keys.jwk(row.public_key, row.key_id) for row in rows})


# ------------------------------------------------------------------ payment session
@router.get("/pay/session")
@router.get("/p/session", include_in_schema=False)
async def payment_form(
    request: Request, session: AsyncSession = Depends(get_session)
):
    settings = get_settings()
    request_row = await payments.session_request(session, request.cookies.get("psess"))
    if request_row is None:
        return templates.TemplateResponse(
            request, "errors/400.html",
            {"message": "This payment session has ended. Scan the code again."},
            status_code=400,
        )

    kiosk = await session.get(Kiosk, request_row.kiosk_id)
    location = await session.get(Location, kiosk.location_id) if kiosk else None
    organisation = await session.get(Organisation, request_row.organisation_id)

    return templates.TemplateResponse(
        request, "pay/form.html",
        {
            "settings": settings,
            "request_row": request_row,
            "kiosk": kiosk,
            "location": location,
            "organisation": organisation,
            "session_seconds": settings.payment_session_ttl_seconds,
            "key_map": await _key_map(session, request_row.organisation_id),
            "address_base": f"{settings.app_base_url.rstrip('/')}/pay/",
        },
    )


@router.post("/pay/session/pay")
@router.post("/p/session/pay", include_in_schema=False)
async def payment_submit(
    request: Request, session: AsyncSession = Depends(get_session)
):
    settings = get_settings()
    request_row = await payments.session_request(session, request.cookies.get("psess"))
    if request_row is None:
        return templates.TemplateResponse(
            request, "public/already.html", {"settings": settings}, status_code=200
        )
    if not limits.allow("pay", request_row.id):
        return templates.TemplateResponse(
            request, "public/already.html", {"settings": settings}, status_code=429
        )

    outcome = await payments.pay(session, request_row)
    if outcome.kind == "already":
        return templates.TemplateResponse(
            request, "public/already.html", {"settings": settings}, status_code=200
        )

    token = result_token(settings.session_secret, request_row.id)
    response = RedirectResponse(f"/pay/result/{request_row.id}?t={token}", status_code=303)
    response.delete_cookie("psess", path="/pay")
    return response


# ------------------------------------------------------------------ result
@router.get("/pay/result/{request_id}")
@router.get("/p/result/{request_id}", include_in_schema=False)
async def result_page(
    request: Request, request_id: str, t: str = "",
    session: AsyncSession = Depends(get_session),
):
    settings = get_settings()
    if not t or not result_token_valid(settings.session_secret, request_id, t):
        from ..access import not_found

        raise not_found()

    request_row = (
        await session.execute(
            select(payments.PaymentRequest).where(payments.PaymentRequest.id == request_id)
        )
    ).scalar_one_or_none()
    if request_row is None:
        from ..access import not_found

        raise not_found()

    transaction = (
        await session.execute(
            select(Transaction).where(Transaction.payment_request_id == request_id)
        )
    ).scalar_one_or_none()
    kiosk = await session.get(Kiosk, request_row.kiosk_id)
    organisation = await session.get(Organisation, request_row.organisation_id)

    template = "public/declined.html" if request_row.status == "declined" else "public/result.html"
    return templates.TemplateResponse(
        request, template,
        {
            "settings": settings, "request_row": request_row, "transaction": transaction,
            "kiosk": kiosk, "organisation": organisation,
        },
    )


# ------------------------------------------------------------------ the address itself
async def _open(request: Request, token: str, session: AsyncSession):
    settings = get_settings()
    if "." not in token:
        return refusal(request, "unknown")
    payload_b64, signature_b64 = token.rsplit(".", 1)

    outcome = await payments.open_address(
        session, payload_b64=payload_b64, signature_b64=signature_b64,
        source_ip=_ip(request), settings=settings,
        # the browser that scanned first keeps its own session for this code
        session_token=request.cookies.get("psess"),
    )
    if isinstance(outcome, payments.Refusal):
        return refusal(request, outcome.reason)

    # The fragment is never sent to the server; the browser checker reads it.
    address = f"{settings.app_base_url.rstrip('/')}/pay/{token}"
    response = RedirectResponse(
        f"/pay/session#u={quote(address, safe='')}",
        status_code=303,
    )
    response.set_cookie(
        "psess", outcome.session_token, max_age=settings.payment_session_ttl_seconds,
        httponly=True, samesite="lax", secure=settings.is_prod, path="/pay",
    )
    return response


@router.get("/pay/{token:path}")
async def open_payment(
    request: Request, token: str, session: AsyncSession = Depends(get_session)
):
    return await _open(request, token, session)


@router.get("/p/{token:path}", include_in_schema=False)
async def open_payment_legacy(
    request: Request, token: str, session: AsyncSession = Depends(get_session)
):
    return await _open(request, token, session)
