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
from ..models import SigningKey
from ..security import keys, limits
from ..services import demo
from ..settings import get_settings
from ..templating import templates

router = APIRouter()
_STATIC = Path(__file__).resolve().parents[1] / "static"


@router.get("/favicon.ico", include_in_schema=False)
async def favicon():
    return Response(
        (_STATIC / "favicon.svg").read_bytes(),
        media_type="image/svg+xml",
        headers={"Cache-Control": "public, max-age=86400"},
    )


def _ip(request: Request) -> str:
    return request.client.host if request.client else "0.0.0.0"


@router.get("/")
async def start(request: Request):
    return templates.TemplateResponse(
        request, "public/landing.html", {"settings": get_settings()}
    )


@router.get("/privacy")
async def privacy_page(request: Request):
    return templates.TemplateResponse(
        request, "public/privacy.html", {"settings": get_settings()}
    )


@router.get("/how")
async def how_page(request: Request):
    return templates.TemplateResponse(
        request, "public/how.html", {"settings": get_settings()}
    )


@router.get("/safety")
async def safety_page(request: Request):
    return templates.TemplateResponse(
        request, "public/safety.html", {"settings": get_settings()}
    )


@router.get("/faq")
async def faq_page(request: Request):
    return templates.TemplateResponse(
        request, "public/faq.html", {"settings": get_settings()}
    )


# Only with DEBUG_STATES=1. A normal visitor never sees a made-up state.
DEMO_STATES = {
    "expired": "public/expired.html",
    "declined": "public/declined.html",
    "wrong-shop": "public/wrong_shop.html",
}


# The public pages a search engine may index. Private and payment routes are
# never listed: a sitemap must not offer a page that only answers a customer
# with a live code. /verify exists, but no page on the site links to it, so it
# stays out of the sitemap.
PUBLIC_PAGES = (("/", 1.0), ("/how", 0.7), ("/safety", 0.7), ("/privacy", 0.5),
                ("/faq", 0.6))

# Private areas that really exist. There is no /admin, /pay, /p or /healthz
# route, so none of them is named here.
ROBOTS_DISALLOW = ("/ops", "/app", "/kiosk", "/signin", "/register", "/api")


def _public_url(path: str) -> str:
    base = get_settings().app_base_url.rstrip("/")
    return base + "/" if path == "/" else base + path


@router.get("/robots.txt", include_in_schema=False)
async def robots():
    lines = ["User-agent: *", ""]
    lines += [f"Disallow: {path}" for path in ROBOTS_DISALLOW]
    lines += ["", f"Sitemap: {_public_url('/sitemap.xml')}", ""]
    return Response(
        "\n".join(lines), media_type="text/plain",
        headers={"Cache-Control": "public, max-age=3600"},
    )


@router.get("/sitemap.xml", include_in_schema=False)
async def sitemap():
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
    settings = get_settings()
    if state and settings.debug_states and state in DEMO_STATES:
        return templates.TemplateResponse(
            request, DEMO_STATES[state], {"settings": settings}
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
    settings = get_settings()
    if not limits.allow("demo", _ip(request)):
        return JSONResponse({"error": "Too many demo codes. Wait a minute."}, status_code=429)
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
    if not limits.allow("demo", _ip(request)):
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
    address = await demo.qr_address(session, request_id)
    if address is None:
        return Response(status_code=404)
    qr = segno.make(address, error="m")
    if qr.version > 15:
        return Response(status_code=500)
    buffer = __import__("io").BytesIO()
    qr.save(buffer, kind="svg", scale=6, border=2, dark="#0B0F14", light="#FFFFFF")
    return HTMLResponse(
        buffer.getvalue().decode(),
        media_type="image/svg+xml",
        headers={"Cache-Control": "no-store"},
    )


# ------------------------------------------------------------------ published keys
def _key_map(rows) -> dict:
    return {row.key_id: keys.jwk(row.public_key, row.key_id) for row in rows}


async def _active_keys(session: AsyncSession, org_id: str):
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
    rows = list(await _active_keys(session, org_id))
    if not rows:
        return JSONResponse({"error": "unknown organisation"}, status_code=404)
    return JSONResponse(
        _key_map(rows), headers={"Cache-Control": "public, max-age=3600"}
    )


@router.get("/.well-known/signum/{org_id}.pem")
@router.get("/.well-known/signet/{org_id}.pem", include_in_schema=False)
async def well_known_pem(org_id: str, session: AsyncSession = Depends(get_session)):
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
    rows = list(await _active_keys(session, org_id))
    return JSONResponse(_key_map(rows), headers={"Cache-Control": "public, max-age=3600"})


@router.get("/pub/{org_id}/{key_id}.pem")
async def public_key_pem(
    org_id: str, key_id: str, session: AsyncSession = Depends(get_session)
):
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
