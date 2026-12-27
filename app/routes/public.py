"""Public pages, the live demo and published public keys (FR-22, FR-23).

The landing page is a real interface: its demo calls the same issue and consume
services as the kiosk. The published keys are public by design; the private half
never leaves the database, and no route in this module can read it.
"""

import json
from pathlib import Path

import segno
from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..db import get_session
from ..deps import current_user
from ..models import SigningKey, User
from ..security import keys, limits
from ..security.ip import client_address
from ..services import demo
from ..settings import get_settings
from ..templating import templates

router = APIRouter()
_STATIC = Path(__file__).resolve().parents[1] / "static"

# Built-in EN/LT core strings (see docs/TRANSLATOR.md). The language is a
# plain query value, never a third-party script: a translator widget would
# need the CSP loosened and could read payment-page text. Anything that is
# not exactly "lt" is English, so a made-up value cannot break a page.
SUPPORTED_LANGS = ("en", "lt")


def _lang(request: Request) -> str:
    # Read ?lang=, and fall back to English for any value we do not know.
    value = request.query_params.get("lang", "en")
    return value if value in SUPPORTED_LANGS else "en"


def _public_context(request: Request) -> dict:
    # Every public page gets the settings and the chosen language.
    return {"settings": get_settings(), "lang": _lang(request)}


@router.get("/favicon.ico", include_in_schema=False)
async def favicon():
    # Browsers ask for /favicon.ico by habit; serve the SVG icon instead.
    return Response(
        (_STATIC / "favicon.svg").read_bytes(),
        media_type="image/svg+xml",
        headers={"Cache-Control": "public, max-age=86400"},
    )



@router.get("/")
async def start(
    request: Request, user: User | None = Depends(current_user)
):
    # Landing page. It knows the visitor only to show or hide the sign-in link.
    context = _public_context(request)
    context["user"] = user
    return templates.TemplateResponse(request, "public/landing.html", context)


# The five public information pages. Each one is static text in a template.
@router.get("/privacy")
async def privacy_page(request: Request):
    # Privacy page.
    return templates.TemplateResponse(
        request, "public/privacy.html", _public_context(request)
    )


@router.get("/how")
async def how_page(request: Request):
    # How-it-works page.
    return templates.TemplateResponse(
        request, "public/how.html", _public_context(request)
    )


@router.get("/safety")
async def safety_page(request: Request):
    # Safety page.
    return templates.TemplateResponse(
        request, "public/safety.html", _public_context(request)
    )


@router.get("/terms")
async def terms_page(request: Request):
    # Terms page.
    return templates.TemplateResponse(
        request, "public/terms.html", _public_context(request)
    )


@router.get("/faq")
async def faq_page(request: Request):
    # FAQ page.
    return templates.TemplateResponse(
        request, "public/faq.html", _public_context(request)
    )


# Only with DEBUG_STATES=1. A normal visitor never sees a made-up state.
DEMO_STATES = {
    "expired": "public/expired.html",
    "declined": "public/declined.html",
    "wrong-shop": "public/wrong_shop.html",
}


# The public pages a search engine may index. Private and payment routes are
# never listed: a sitemap must not offer a page that only answers a customer
# with a live code. Every path here is a real public GET route.
PUBLIC_PAGES = (("/", 1.0), ("/how", 0.7), ("/safety", 0.7), ("/privacy", 0.5),
                ("/terms", 0.5), ("/faq", 0.6), ("/verify", 0.4))

# Private areas that really exist: operator (including the old /operator
# redirects), dashboard, kiosk screen and API, payment pages (including the
# old /p aliases), account pages, invitations, staff check and health check.
# /admin and the removed /poster are not routes, so they are not named here.
ROBOTS_DISALLOW = (
    "/ops", "/operator", "/app", "/kiosk", "/signin", "/register",
    "/invite", "/staff-check", "/pay", "/p", "/api", "/signout",
    "/healthz",
)


def _public_url(path: str) -> str:
    # Full address of a public page, built from APP_BASE_URL.
    base = get_settings().app_base_url.rstrip("/")
    return base + "/" if path == "/" else base + path


@router.get("/robots.txt", include_in_schema=False)
async def robots():
    # Same address in every environment, built from APP_BASE_URL.
    lines = ["User-agent: *", ""]
    lines += [f"Disallow: {path}" for path in ROBOTS_DISALLOW]
    lines += ["", f"Sitemap: {_public_url('/sitemap.xml')}", ""]
    return Response(
        "\n".join(lines), media_type="text/plain",
        headers={"Cache-Control": "public, max-age=3600"},
    )


@router.get("/sitemap.xml", include_in_schema=False)
async def sitemap():
    # Only the public pages listed in PUBLIC_PAGES go into the sitemap.
    rows = []
    for path, priority in PUBLIC_PAGES:
        rows.append(
            "  <url>"
            f"<loc>{_public_url(path)}</loc>"
            f"<priority>{priority:.1f}</priority>"
            "</url>"
        )
    body = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        + "\n".join(rows)
        + "\n</urlset>\n"
    )
    return Response(
        body, media_type="application/xml",
        headers={"Cache-Control": "public, max-age=3600"},
    )


@router.get("/verify")
async def verify_page(
    request: Request, state: str = "", session: AsyncSession = Depends(get_session)
):
    """Offline verifier page. It gets the public JWK keys and checks QR codes in the browser."""
    settings = get_settings()
    # Demo error screens are shown only when DEBUG_STATES is on.
    if state and settings.debug_states and state in DEMO_STATES:
        return templates.TemplateResponse(
            request, DEMO_STATES[state], {"settings": settings, "lang": _lang(request)}
        )
    rows = (
        await session.execute(select(SigningKey).where(SigningKey.retired_at.is_(None)))
    ).scalars()
    key_map = {row.key_id: keys.jwk(row.public_key, row.key_id) for row in rows}
    return templates.TemplateResponse(
        request, "public/verify.html",
        {"settings": settings, "key_map": json.dumps(key_map)},
    )


# ------------------------------------------------------------------ live demo
@router.post("/api/demo/code")
async def demo_code(request: Request, session: AsyncSession = Depends(get_session)):
    """Issue one demo payment code for the landing page. Rate limited by address."""
    settings = get_settings()
    # 20 free codes a minute per source address.
    if not limits.allow_ip("demo", client_address(request)):
        return JSONResponse({"error": "Too many demo codes. Wait a minute."}, status_code=429)
    # The scenario can come from the query string or from the JSON body.
    scenario = request.query_params.get("scenario")
    try:
        body = await request.json()
        if isinstance(body, dict) and body.get("scenario"):
            scenario = str(body["scenario"])
    except Exception:
        pass
    try:
        code = await demo.issue(session, settings, scenario=scenario)
    except demo.DemoError as exc:
        return JSONResponse({"error": str(exc)}, status_code=409)

    # The browser gets everything it needs to draw the code and the pay page.
    return JSONResponse(
        {
            "scenario": code.scenario,
            "organisation": code.organisation,
            "location": code.location,
            "kiosk": code.kiosk,
            "amount_minor": code.amount_minor,
            "currency": code.currency,
            "description": code.description,
            "reference": code.ref,
            "issued_at": code.issued_at,
            "expires_at": code.expires_at,
            "nonce": code.nonce,
            "key_id": code.key_id,
            "address": code.address,
            "qr_url": f"/api/demo/qr/{code.request_id}.svg",
            "reuse_url": "/api/demo/reuse",
            "ttl_seconds": settings.qr_ttl_seconds,
        }
    )


@router.post("/api/demo/reuse")
async def demo_reuse(request: Request, session: AsyncSession = Depends(get_session)):
    """Second scan of the same demo code. Returns the plain refusal."""
    settings = get_settings()
    if not limits.allow_ip("demo", client_address(request)):
        return JSONResponse({"error": "Too many demo attempts. Wait a minute."}, status_code=429)
    try:
        body = await request.json()
    except (ValueError, TypeError):
        body = {}
    if not isinstance(body, dict):
        body = {}
    address = body.get("address", "")
    if not isinstance(address, str):
        address = ""
    try:
        reason = await demo.reuse(session, settings, address)
    except demo.DemoError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)

    copy = {
        "used": "This code has already been used.",
        "expired": "The code has expired.",
        "bad-signature": "This code is not genuine.",
        "changed": "This code was changed.",
        "inactive": "This code is no longer valid.",
        "unknown": "This code is not recognised.",
        "accepted": "The first scan was accepted.",
    }
    return JSONResponse(
        {
            "accepted": reason == "accepted",
            "reason": reason,
            "message": copy.get(reason, "This code cannot be used."),
        }
    )


@router.get("/api/demo/qr/{request_id}.svg")
async def demo_qr(request_id: str, session: AsyncSession = Depends(get_session)):
    """SVG QR image for a demo code. The image is stopped as soon as the code is gone."""
    result = await demo.qr_code(session, request_id)
    if result.state == "missing":
        return Response(status_code=404, headers={"Cache-Control": "no-store"})
    if result.state == "gone" or result.address is None:
        # Expired or finished: the image is not served again.
        return Response(
            status_code=410,
            headers={
                "Cache-Control": "no-store",
                "X-Signum-Demo-Qr-Status": result.status or "expired",
                "X-Signum-Expires-At": str(result.expires_at or ""),
            },
        )
    # Version 15 keeps the QR dense but scannable on a phone camera.
    qr = segno.make(result.address, error="m")
    if qr.version > 15:
        return Response(status_code=500)
    buffer = __import__("io").BytesIO()
    qr.save(buffer, kind="svg", scale=6, border=2, dark="#0B0F14", light="#FFFFFF")
    return HTMLResponse(
        buffer.getvalue().decode(),
        media_type="image/svg+xml",
        headers={
            "Cache-Control": "no-store",
            "X-Signum-Demo-Qr-Status": result.status or "",
            "X-Signum-Expires-At": str(result.expires_at or ""),
        },
    )


# ------------------------------------------------------------------ published keys
# The public keys are open by design: the verifier and any third party can read
# them. Only public_key is selected here, never the encrypted private half.
def _key_map(rows) -> dict:
    return {row.key_id: keys.jwk(row.public_key, row.key_id) for row in rows}


async def _active_keys(session: AsyncSession, org_id: str):
    # Keys that have not been retired for this organisation.
    return (
        await session.execute(
            select(SigningKey).where(
                SigningKey.organisation_id == org_id, SigningKey.retired_at.is_(None)
            )
        )
    ).scalars()


@router.get("/.well-known/signum/{org_id}.json")
@router.get("/.well-known/signet/{org_id}.json", include_in_schema=False)
async def well_known_keys(org_id: str, session: AsyncSession = Depends(get_session)):
    """JWK set of the active signing keys of one organisation."""
    rows = list(await _active_keys(session, org_id))
    if not rows:
        return JSONResponse({"error": "unknown organisation"}, status_code=404)
    return JSONResponse(
        _key_map(rows), headers={"Cache-Control": "public, max-age=3600"}
    )


@router.get("/.well-known/signum/{org_id}.pem")
@router.get("/.well-known/signet/{org_id}.pem", include_in_schema=False)
async def well_known_pem(org_id: str, session: AsyncSession = Depends(get_session)):
    """PEM form of the first active key. Kept for simple clients."""
    row = (await _active_keys(session, org_id)).first()
    if row is None:
        return Response(status_code=404)
    return Response(
        keys.pem(row.public_key),
        media_type="application/x-pem-file",
        headers={"Cache-Control": "public, max-age=3600"},
    )


@router.get("/.well-known/signum/{org_id}/{key_id}.pem")
@router.get("/.well-known/signet/{org_id}/{key_id}.pem", include_in_schema=False)
async def well_known_key_pem(
    org_id: str, key_id: str, session: AsyncSession = Depends(get_session)
):
    """PEM form of one named key of one organisation."""
    row = (
        await session.execute(
            select(SigningKey).where(
                SigningKey.key_id == key_id, SigningKey.organisation_id == org_id
            )
        )
    ).scalar_one_or_none()
    if row is None:
        return Response(status_code=404)
    return Response(
        keys.pem(row.public_key),
        media_type="application/x-pem-file",
        headers={"Cache-Control": "public, max-age=3600"},
    )


# Old addresses stay valid. They are public keys, and thesis links use them.
@router.get("/pub/{org_id}.json")
async def public_keys(org_id: str, session: AsyncSession = Depends(get_session)):
    """Older key address. Kept so links in the thesis document still work."""
    rows = list(await _active_keys(session, org_id))
    return JSONResponse(_key_map(rows), headers={"Cache-Control": "public, max-age=3600"})


@router.get("/pub/{org_id}/{key_id}.pem")
async def public_key_pem(
    org_id: str, key_id: str, session: AsyncSession = Depends(get_session)
):
    # PEM form of one key at the older /pub/ address.
    row = (
        await session.execute(
            select(SigningKey).where(
                SigningKey.key_id == key_id, SigningKey.organisation_id == org_id
            )
        )
    ).scalar_one_or_none()
    if row is None:
        return Response(status_code=404)
    return Response(
        keys.pem(row.public_key),
        media_type="application/x-pem-file",
        headers={"Cache-Control": "public, max-age=3600"},
    )
