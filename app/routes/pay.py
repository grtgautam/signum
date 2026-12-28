"""The customer side: open a payment address, pay once, see the result.

The address is ``/pay/<payload>.<signature>``. The old ``/p/`` paths stay as
aliases so earlier links and the thesis evidence still resolve. The signature is
checked on the server before this page trusts a single field, and the form
carries the same address in an URL fragment so the browser can check it again
with the Web Crypto API without a server call.

The phone surface is check-first: organisation, place, amount and the
kiosk-entered context (plate, order or table) are the first thing on the
screen, in that order, before any verification detail. If the context is
not the customer's, "This is not mine" cancels the payment session on the
server, so no payable session is left behind and the kiosk screen reacts
to the dead code on its next poll.
"""

import json
import math
import time
from datetime import datetime, timezone
from urllib.parse import quote, urlsplit

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..db import get_session
from ..ids import result_token, result_token_valid
from ..models import Kiosk, Location, Organisation, SigningKey, Transaction
from ..security import keys, limits
from ..security.ip import client_address
from ..services import events, kiosk_context, payments
from ..settings import get_settings
from ..templating import templates

router = APIRouter()

# Customer-facing refusal copy, split by what actually happened. The keys
# are the ``detail`` vocabulary from services.payments; the coarse reason
# (second phone / already paid / already declined all stay "used") is kept
# in the X-Refusal-Reason header for the existing evidence, while the
# person holding the phone reads the specific line. Refusal pages never
# show the organisation, amount or context: whoever scanned a copied code
# learns only which state it is in, nothing about the payment itself.
REFUSAL_COPY = {
    "expired": (
        "The code has expired.",
        "A code lasts 90 seconds. Go back to the kiosk screen and get a new code.",
    ),
    "second-phone": (
        "This code has already been used. It is open on another phone.",
        "Only the phone that scanned first can pay it. If that was not "
        "you, do not pay. Go back to the kiosk screen and get a new code.",
    ),
    "already-paid": (
        "This code has already been used. This payment is already paid.",
        "This payment has already been handled. Nothing more will be "
        "charged. If you did not pay it, check the kiosk screen and keep your receipt reference.",
    ),
    "already-declined": (
        "This code has already been used. The payment was declined.",
        "No money was taken. Go back to the kiosk screen and get a new code.",
    ),
    "session-timeout": (
        "Your payment session has timed out.",
        "The time to pay on this phone ran out, so this code can no "
        "longer be paid. No money was taken. Go back to the kiosk screen and get a new code.",
    ),
    "cancelled": (
        "This payment was cancelled.",
        "It was cancelled before payment, so this code can "
        "no longer be paid. No money was taken. Go back to the kiosk screen and get a new code.",
    ),
    "already-started": (
        "This payment has already started.",
        "Do not pay again. Check the kiosk screen for the result, and "
        "start again on the kiosk screen only if it does not change.",
    ),
    "used": ("This code has already been used.", "Go back to the kiosk screen and get a new code."),
    "bad-signature": ("This code is not genuine.", "Do not pay. Only scan a live code shown on the kiosk screen."),
    "changed": ("This code was changed.", "Do not pay. Only scan a live code shown on the kiosk screen."),
    "inactive": ("This code is no longer valid.", "Go back to the kiosk screen and get a new code."),
    "closed": ("This shop is closed.", "Do not pay. Try again when the shop is open."),
    "unknown": ("This code is not recognised.", "Go back to the kiosk screen and get a new code."),
    "already-handled": (
        "This payment has already been handled.",
        "Nothing more will be charged. If you did not expect this, check the kiosk screen and keep your receipt reference.",
    ),
}

# Coarse reason for each detail, for the X-Refusal-Reason header.
_DETAIL_REASON = {
    "second-phone": "used",
    "already-paid": "used",
    "already-declined": "used",
    "already-started": "used",
    "already-handled": "used",
}


def refusal(request: Request, reason: str, detail: str = "",
            status_code: int = 200) -> HTMLResponse:
    # Refusal page with the right sentence for this detail, plus two headers
    # that record the reason for tests and logs.
    detail = detail or reason
    line1, line2 = REFUSAL_COPY.get(detail, REFUSAL_COPY["unknown"])
    response = templates.TemplateResponse(
        request, "pay/refused.html",
        {
            "settings": get_settings(), "reason": reason, "detail": detail,
            "line1": line1, "line2": line2,
        },
        status_code=status_code,
    )
    response.headers["X-Refusal-Reason"] = reason
    response.headers["X-Refusal-Detail"] = detail
    return response


def _holder_refusal(request: Request, detail: str) -> HTMLResponse:
    """The split message for the phone that holds (or held) the session."""
    return refusal(request, _DETAIL_REASON.get(detail, detail), detail)


def _cross_site_post(request: Request) -> bool:
    """True when a browser POST clearly comes from another site.

    The payment session cookie is SameSite=Lax, so a cross-site form post
    already arrives without it and finds no session. This is the second
    lock, in the same spirit as the existing pay flow (which has no CSRF
    token field to copy): when the browser sends an Origin, it must be
    this site — the configured base URL or the Host the request came to.
    A missing Origin (a non-browser client) is left to the cookie check,
    which is the part that actually authorises pay and cancel.
    """
    # Browsers cannot forge Sec-Fetch-Site. A same-origin post is this
    # site even when a tunnel/proxy rewrote Host or APP_BASE_URL is stale.
    fetch_site = (request.headers.get("sec-fetch-site") or "").lower()
    if fetch_site == "cross-site":
        return True
    if fetch_site in ("same-origin", "same-site", "none"):
        return False
    origin = request.headers.get("origin")
    # Some phone QR-scanner webviews send Origin: null for a same-site
    # form post. The SameSite=Lax session cookie is the authorisation;
    # a cross-site post arrives without it and finds no session.
    if not origin or origin == "null":
        return False
    origin_host = urlsplit(origin).netloc.lower()
    if not origin_host:
        return True
    forwarded_host = (request.headers.get("x-forwarded-host") or "").split(",")[0].strip()
    allowed = {
        urlsplit(get_settings().app_base_url).netloc.lower(),
        (request.headers.get("host") or "").lower(),
        forwarded_host.lower(),
    }
    return origin_host not in allowed


def _context_question(request_row) -> str | None:
    """The check-this-is-yours question, in the customer's own terms."""
    if not request_row.context_value:
        return None
    shown = kiosk_context.row_display_value(request_row)
    if request_row.context_type == "parking_plate":
        return f"Vehicle plate {shown} — is this your car?"
    if request_row.context_type == "order_number":
        return f"Order number {shown} — is this your order?"
    if request_row.context_type == "table":
        return f"Table number {shown} — is this your table?"
    label = request_row.context_label or "Reference"
    return f"{label} {shown} — is this yours?"


def _initials(name: str | None) -> str:
    """Logo fallback: up to two initials, so the payee is still recognisable.

    Legal-form words are dropped first, so "Evertas, UAB" is EV, not EU.
    """
    legal_forms = {"uab", "ab", "mb", "vsi", "ltd", "llc", "inc", "gmbh", "ou", "sia"}
    words = [
        word for word in (name or "").replace(",", " ").split()
        if word and word.lower().strip(".") not in legal_forms
    ]
    if not words:
        return "?"
    if len(words) == 1:
        return words[0][:2].upper()
    return (words[0][0] + words[1][0]).upper()


async def _key_map(session: AsyncSession, organisation_id: str) -> str:
    # Public keys as JSON for the in-browser signature check on the pay page.
    rows = (
        await session.execute(
            select(SigningKey).where(
                SigningKey.organisation_id == organisation_id,
                SigningKey.retired_at.is_(None),
            )
        )
    ).scalars()
    return json.dumps({row.key_id: keys.jwk(row.public_key, row.key_id) for row in rows})


async def _place(session: AsyncSession, request_row):
    # The organisation, location and kiosk names shown on the pay and receipt pages.
    kiosk = await session.get(Kiosk, request_row.kiosk_id)
    location = await session.get(Location, kiosk.location_id) if kiosk else None
    organisation = await session.get(Organisation, request_row.organisation_id)
    return organisation, location, kiosk


# ------------------------------------------------------------------ payment session
@router.get("/pay/session")
@router.get("/p/session", include_in_schema=False)
async def payment_form(
    request: Request, session: AsyncSession = Depends(get_session)
):
    """Show the pay page for the phone that holds the payment-session cookie."""
    settings = get_settings()
    # The cookie names the payment request; the URL carries no session id.
    request_row = await payments.session_request(session, request.cookies.get("psess"))
    if request_row is None:
        # Say why, when this phone is the one that held the session:
        # cancelled, already paid and timed out are different answers.
        # A phone with no (or a wrong) cookie learns nothing.
        holder = await payments.holder_request(session, request.cookies.get("psess"))
        detail = payments.holder_detail(holder)
        if detail == "cancelled":
            return await _cancelled_page(request, session, holder)
        if detail is not None:
            return _holder_refusal(request, detail)
        return templates.TemplateResponse(
            request, "errors/400.html",
            {"message": "This payment session has ended. Scan the code again."},
            status_code=400,
        )

    organisation, location, kiosk = await _place(session, request_row)

    # The real time left on the server-side session, not the full TTL:
    # reloading the page must not restart the countdown.
    expires_at = request_row.session_expires_at
    if expires_at is not None and expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    remaining = (
        max(0, math.ceil((expires_at - datetime.now(timezone.utc)).total_seconds()))
        if expires_at is not None else 0
    )

    return templates.TemplateResponse(
        request, "pay/form.html",
        {
            "settings": settings,
            "request_row": request_row,
            "kiosk": kiosk,
            "location": location,
            "organisation": organisation,
            "org_initials": _initials(organisation.name if organisation else None),
            "context_question": _context_question(request_row),
            "session_seconds": remaining,
            "session_expires_at": expires_at.isoformat() if expires_at else "",
            "countdown_text": f"{remaining // 60}:{remaining % 60:02d}",
            "key_map": await _key_map(session, request_row.organisation_id),
            "address_base": f"{settings.app_base_url.rstrip('/')}/pay/",
        },
    )


@router.post("/pay/session/pay")
@router.post("/p/session/pay", include_in_schema=False)
async def payment_submit(
    request: Request, session: AsyncSession = Depends(get_session)
):
    """Pay now. One claim only: a double submit or a second phone cannot pay twice."""
    settings = get_settings()
    # Refuse a clear cross-site post before reading anything.
    if _cross_site_post(request):
        return refusal(request, "unknown", "unknown", status_code=400)
    request_row = await payments.session_request(session, request.cookies.get("psess"))
    if request_row is None:
        holder = await payments.holder_request(session, request.cookies.get("psess"))
        detail = payments.holder_detail(holder)
        if detail == "cancelled":
            return await _cancelled_page(request, session, holder)
        if detail is not None:
            return _holder_refusal(request, detail)
        return refusal(request, "used", "already-handled")
    # Ten pay attempts per minute for one payment request.
    if not limits.allow("pay", request_row.id):
        return refusal(request, "used", "already-handled", status_code=429)

    outcome = await payments.pay(
        session, request_row, session_token=request.cookies.get("psess")
    )
    if outcome.kind == "already":
        # Lost the claim to a cancel, a payment or another submit: name it.
        holder = await payments.holder_request(session, request.cookies.get("psess"))
        detail = payments.holder_detail(holder)
        if detail == "cancelled":
            return await _cancelled_page(request, session, holder)
        if detail is not None:
            return _holder_refusal(request, detail)
        return refusal(request, "used", "already-handled")

    if outcome.kind == "declined":
        # A declined payment is a security-relevant money event; show it
        # in the security log as well as in Transactions.
        await events.log(
            session, type=events.PAYMENT_DECLINED,
            organisation_id=request_row.organisation_id,
            kiosk_id_verified=request_row.kiosk_id,
            source_address=client_address(request),
            secret=settings.session_secret,
        )
        await session.commit()

    # The receipt is reached with a short-lived signed token, not the cookie.
    token = result_token(settings.session_secret, request_row.id)
    response = RedirectResponse(f"/pay/result/{request_row.id}?t={token}", status_code=303)
    response.delete_cookie("psess", path="/pay")
    return response


async def _cancelled_page(request: Request, session: AsyncSession, request_row):
    # The customer pressed "This is not mine" on the phone.
    organisation, location, kiosk = await _place(session, request_row)
    response = templates.TemplateResponse(
        request, "pay/cancelled.html",
        {
            "settings": get_settings(), "request_row": request_row,
            "organisation": organisation, "location": location, "kiosk": kiosk,
            "context_question": _context_question(request_row),
        },
        status_code=200,
    )
    response.headers["X-Refusal-Reason"] = "cancelled"
    response.headers["X-Refusal-Detail"] = "cancelled"
    return response


@router.post("/pay/session/cancel")
@router.post("/p/session/cancel", include_in_schema=False)
async def payment_cancel(
    request: Request, session: AsyncSession = Depends(get_session)
):
    """\"This is not mine\": kill the payable session, take no money.

    Authorised exactly like paying: only the browser holding the
    payment-session cookie for this code can do it, and a cross-site post
    is refused before anything is looked up. A second phone, a forged
    cookie and no cookie all get the same generic answer and change
    nothing, so the endpoint is not an oracle for other people's codes.
    The cookie is deliberately kept: a repeat cancel from the same phone
    answers the same cancelled page (idempotent), and a later pay attempt
    from it is told the payment was cancelled.
    """
    if _cross_site_post(request):
        return refusal(request, "unknown", "unknown", status_code=400)
    outcome = await payments.cancel_session(session, request.cookies.get("psess"))
    if outcome.kind in ("cancelled", "already-cancelled"):
        if outcome.kind == "cancelled" and outcome.request is not None:
            await events.log(
                session, type=events.PAYMENT_CANCELLED,
                organisation_id=outcome.request.organisation_id,
                kiosk_id_verified=outcome.request.kiosk_id,
                source_address=client_address(request),
                secret=get_settings().session_secret,
            )
            await session.commit()
        return await _cancelled_page(request, session, outcome.request)
    if outcome.kind == "unknown":
        return templates.TemplateResponse(
            request, "errors/400.html",
            {"message": "This payment session has ended. Scan the code again."},
            status_code=400,
        )
    return _holder_refusal(request, outcome.kind)


# ------------------------------------------------------------------ result
@router.get("/pay/result/{request_id}")
@router.get("/p/result/{request_id}", include_in_schema=False)
async def result_page(
    request: Request, request_id: str, t: str = "",
    session: AsyncSession = Depends(get_session),
):
    """Receipt page (paid) or decline page. Only a valid result token opens it."""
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
    organisation, location, kiosk = await _place(session, request_row)

    # A result link must never dress an unpaid code up as a receipt.
    if request_row.status not in ("paid", "declined"):
        detail = payments.holder_detail(request_row) or "already-handled"
        if detail == "cancelled":
            return await _cancelled_page(request, session, request_row)
        return _holder_refusal(request, detail)

    # The receipt link carries its own 15-minute expiry; say how much of
    # it is left so the customer saves the receipt before it stops working.
    try:
        receipt_minutes_left = max(0, math.ceil((int(t.split(".", 1)[0]) - time.time()) / 60))
    except (ValueError, IndexError):
        receipt_minutes_left = 0

    template = "pay/declined.html" if request_row.status == "declined" else "pay/result.html"
    return templates.TemplateResponse(
        request, template,
        {
            "settings": settings, "request_row": request_row, "transaction": transaction,
            "kiosk": kiosk, "location": location, "organisation": organisation,
            "org_initials": _initials(organisation.name if organisation else None),
            "receipt_minutes_left": receipt_minutes_left,
        },
    )


# ------------------------------------------------------------------ the address itself
async def _open(request: Request, token: str, session: AsyncSession):
    """Open a scanned code address. Shared by /pay/ and the old /p/ path."""
    settings = get_settings()
    # Scan flood limit, per source address, before any signature work
    # or event write. A genuine customer opens a code once (plus a
    # same-phone reopen); the bucket is far above that.
    if not limits.allow_ip("scan", client_address(request)):
        return refusal(request, "unknown", "unknown", status_code=429)
    if "." not in token:
        return refusal(request, "unknown")
    payload_b64, signature_b64 = token.rsplit(".", 1)

    outcome = await payments.open_address(
        session, payload_b64=payload_b64, signature_b64=signature_b64,
        source_address=client_address(request), settings=settings,
        # the browser that scanned first keeps its own session for this code
        session_token=request.cookies.get("psess"),
    )
    if isinstance(outcome, payments.Refusal):
        return refusal(request, outcome.reason, outcome.detail_or_reason)

    # The fragment is never sent to the server; the browser checker reads it.
    # The kiosk language hint (?lang=lt on the QR address) is carried on
    # the redirect query so the phone opens in Lithuanian at once; the
    # signed address in the fragment stays clean and unchanged.
    address = f"{settings.app_base_url.rstrip('/')}/pay/{token}"
    lang_query = "?lang=lt" if request.query_params.get("lang") == "lt" else ""
    response = RedirectResponse(
        f"/pay/session{lang_query}#u={quote(address, safe='')}",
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
    """The address inside the QR code: /pay/<payload>.<signature>."""
    return await _open(request, token, session)


@router.get("/p/{token:path}", include_in_schema=False)
async def open_payment_legacy(
    request: Request, token: str, session: AsyncSession = Depends(get_session)
):
    """Old /p/ address, same handler as /pay/."""
    return await _open(request, token, session)
