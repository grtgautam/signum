"""Regression tests for the second live-testing bug round.

Covers: local-only /verify check, kiosk default/custom amount ceiling and
required reference wording, event advice and empty state, status counts,
transaction search without Audit rows, registration confirmations and
password show toggles, slideshow step labels and pricing spacing.
"""

import math
import re
from pathlib import Path

from sqlalchemy import func, select
from starlette.requests import Request

from conftest import csrf, first_location, kiosk_headers, make_org, signin
from app.services import events
from app.settings import get_settings
from app.templating import templates

ROOT = Path(__file__).resolve().parent.parent


def _tag_with(html: str, marker: str) -> str:
    start = html.index(marker)
    end = html.index(">", start) + 1
    return html[start:end]


# ------------------------------------------------------------------ verify
def test_verify_page_never_puts_the_pasted_address_in_the_url():
    html = (ROOT / "app/templates/public/verify.html").read_text(encoding="utf-8")
    script = (ROOT / "app/static/verify.js").read_text(encoding="utf-8")
    assert 'action="/verify"' not in html
    assert 'name="u"' not in html
    assert "URLSearchParams(window.location.search)" not in script
    assert "fromQuery" not in script
    assert 'pasteForm.addEventListener("submit"' in script
    assert "event.preventDefault();" in script
    assert "window.history.replaceState" in script
    assert "is never put in the\n      page address" in html
    for forbidden in ("fetch(", "XMLHttpRequest", "WebSocket", "sendBeacon"):
        assert forbidden not in script


async def test_verify_does_not_echo_or_keep_query_value(client):
    await make_org()
    pasted = "https://signum.example/pay/DUMMY.SECRET-LOOKING-VALUE"
    page = await client.get("/verify", params={"u": pasted})
    assert page.status_code == 200
    # The server route ignores the query value; it is never rendered back.
    assert "SECRET-LOOKING-VALUE" not in page.text
    assert 'name="u"' not in page.text


# --------------------------------------------------------------- kiosk limits
async def _enrol_custom(client, location_id, *, name="Cafe kiosk", **fields):
    token = csrf((await client.get("/app/locations")).text)
    data = {
        "name": name, "csrf": token, "amount_mode": "customer",
        "allow_custom_amount": "1", "show_presets": "0",
    }
    data.update(fields)
    response = await client.post(f"/app/locations/{location_id}/kiosks/new", data=data)
    assert response.status_code == 200, response.text
    kiosk_id = re.search(r"<code>([A-Z0-9]{12})</code>", response.text).group(1)
    secret = re.search(r"<code>(ksk_[^<]+)</code>", response.text).group(1)
    return kiosk_id, secret


async def _issue(client, kiosk_id, secret, amount, description="Coffee"):
    return await client.post(
        "/kiosk/api/codes",
        json={"amount_minor": amount, "currency": "EUR", "description": description},
        headers=kiosk_headers(kiosk_id, secret),
    )


async def test_kiosk_default_maximum_is_sane_reported_and_enforced(client):
    from app.db import SessionLocal
    from app.models import PaymentRequest

    await make_org()
    await signin(client)
    location_id = await first_location(client)
    kiosk_id, secret = await _enrol_custom(client, location_id)

    me = await client.get("/kiosk/api/me", headers=kiosk_headers(kiosk_id, secret))
    assert me.status_code == 200
    assert me.json()["max_amount_minor"] == 100000  # 1000.00 EUR default

    ok = await _issue(client, kiosk_id, secret, 100000)
    assert ok.status_code == 200, ok.text

    async with SessionLocal() as session:
        before = (await session.execute(
            select(func.count()).select_from(PaymentRequest)
        )).scalar_one()

    too_high = await _issue(client, kiosk_id, secret, 100001)
    assert too_high.status_code == 409
    assert "maximum" in too_high.json()["error"]
    million = await _issue(client, kiosk_id, secret, 99999999)
    assert million.status_code == 409
    assert "maximum" in million.json()["error"]

    async with SessionLocal() as session:
        after = (await session.execute(
            select(func.count()).select_from(PaymentRequest)
        )).scalar_one()
    assert after == before, "a rejected amount must not create a payment request"


async def test_kiosk_explicit_maximum_is_still_respected(client):
    await make_org()
    await signin(client)
    location_id = await first_location(client)
    kiosk_id, secret = await _enrol_custom(
        client, location_id, max_amount="20.00",
    )
    me = await client.get("/kiosk/api/me", headers=kiosk_headers(kiosk_id, secret))
    assert me.json()["max_amount_minor"] == 2000
    assert (await _issue(client, kiosk_id, secret, 2001)).status_code == 409
    assert (await _issue(client, kiosk_id, secret, 2000)).status_code == 200


def test_kiosk_reference_is_marked_required_and_missing_reason_is_named():
    screen = (ROOT / "app/templates/kiosk/screen.html").read_text(encoding="utf-8")
    script = (ROOT / "app/static/kiosk.js").read_text(encoding="utf-8")
    assert 'required aria-required="true"' in screen
    assert "* required" in screen and "* privaloma" in screen
    assert "summaryEnterReason: \"Enter what it is for\"" in script
    assert "summaryEnterReason: \"Nurodykite, už ką mokate\"" in script
    assert "reason || t(\"summaryEnterReason\")" in script
    assert "keypadError.textContent === t(\"sayWhatFor\")" in script
    # Default ceiling fallback is 1000.00 EUR, not 999999.99.
    assert "100000" in script and "99999999" not in script


# ------------------------------------------------------------------ events
async def test_security_events_empty_state_and_type_advice(client):
    info = await make_org()
    await signin(client)
    empty = await client.get("/app/security-events")
    assert "No security events yet" in empty.text

    from app.db import SessionLocal

    async with SessionLocal() as session:
        for kind in (events.SIGNIN_FAILED, events.TOTP_FAILED,
                     events.PAYMENT_CANCELLED, events.PAYMENT_DECLINED):
            await events.log(session, type=kind, organisation_id=info["org_id"])
        await session.commit()

    page = await client.get("/app/security-events")
    assert page.status_code == 200
    assert "No security events yet" not in page.text
    assert "No verified-device events" not in page.text
    assert events.ACCOUNT_ADVICE in page.text
    assert events.KIOSK_QR_ADVICE in page.text
    # A wrong-password event never gets kiosk advice on the filtered page.
    wrong = await client.get("/app/security-events?type=signin_failed")
    assert events.ACCOUNT_ADVICE in wrong.text
    assert events.KIOSK_QR_ADVICE not in wrong.text
    # Security failures stay out of the Audit log.
    audit = await client.get("/app/audit")
    assert events.PLAIN[events.SIGNIN_FAILED][:30] not in audit.text


# --------------------------------------------------------------- status counts
async def test_status_counts_agree_and_explain_stale(client):
    from datetime import datetime, timedelta, timezone
    from app.db import SessionLocal
    from app.models import Kiosk, Location

    info = await make_org()
    await signin(client)
    location_id = await first_location(client)
    now = datetime.now(timezone.utc)
    async with SessionLocal() as session:
        kiosk = (await session.execute(
            select(Kiosk).where(Kiosk.organisation_id == info["org_id"])
        )).scalars().first()
        if kiosk is None:
            kiosk = Kiosk(
                id="STALEKIOSK01", location_id=location_id,
                organisation_id=info["org_id"], name="Stale till",
                secret_hash=b"x", status="active", amount_mode="customer",
            )
            session.add(kiosk)
        kiosk.last_seen_at = now - timedelta(days=8)
        session.add(Kiosk(
            id="LIVEKIOSK001", location_id=location_id,
            organisation_id=info["org_id"], name="Live till",
            secret_hash=b"x", status="active", amount_mode="customer",
            last_seen_at=now,
        ))
        await session.commit()

    overview = await client.get("/app")
    kiosks = await client.get("/app/kiosks")
    settings = await client.get("/app/settings")
    assert overview.status_code == kiosks.status_code == settings.status_code == 200
    for page in (overview, kiosks, settings):
        assert "Seen now = contact in the last 3 minutes" in page.text
        assert "Not seen 7+ days = no contact for 7 days or more" in page.text
        assert "needs attention" in page.text.lower()
        assert "1 seen now" in page.text
    # Overview KPI value equals Kiosks and Settings attention count.
    m = re.search(r'Needs attention</p>\s*<p class="kpi-value">(\d+)</p>', overview.text)
    assert m and int(m.group(1)) == 1
    assert "Needs attention: 1" in kiosks.text
    assert "<dt>Needs attention</dt><dd>1</dd>" in settings.text


def test_status_key_and_label_default_to_now():
    from datetime import datetime, timedelta, timezone
    from types import SimpleNamespace
    from app.services import kiosks

    now = datetime.now(timezone.utc)
    stale = SimpleNamespace(status="active", last_seen_at=now - timedelta(days=8))
    fresh = SimpleNamespace(status="active", last_seen_at=now - timedelta(minutes=1))
    assert kiosks.status_key(stale) == "stale"
    assert kiosks.status_label(stale) == "Not seen 7+ days"
    assert kiosks.status_key(fresh) == "active"
    assert kiosks.status_label(fresh) == "Seen now"


# ------------------------------------------------------------------- audit
async def test_transaction_search_writes_no_audit_entry(client):
    info = await make_org()
    await signin(client)
    page = await client.get("/app/transactions")
    token = csrf(page.text)
    searched = await client.post(
        "/app/transactions", data={"csrf": token, "q": "ABC123"}
    )
    assert searched.status_code == 200
    from app.db import SessionLocal
    from app.models import AuditLog

    async with SessionLocal() as session:
        rows = (await session.execute(
            select(AuditLog).where(AuditLog.organisation_id == info["org_id"])
        )).scalars().all()
    assert all(row.action != "transactions.searched" for row in rows)
    assert "Transactions searched" not in (await client.get("/app/audit")).text


# ------------------------------------------------------------- registration
def test_registration_has_confirm_fields_show_buttons_and_server_checks():
    html = (ROOT / "app/templates/auth/register.html").read_text(encoding="utf-8")
    script = (ROOT / "app/static/register_wizard.js").read_text(encoding="utf-8")
    route = (ROOT / "app/routes/auth.py").read_text(encoding="utf-8")
    for marker in (
        'name="email_confirm"', 'name="confirm_password"',
        'data-toggle-password', 'aria-controls="register-password"',
        'aria-controls="confirm-password"', 'data-password-confirm-error',
        'data-email-confirm-error', 'name="agree_terms"',
    ):
        assert marker in html, marker
    assert "The two passwords do not match." in script
    assert "The two email addresses do not match." in script
    assert "validateConfirmPassword" in script
    assert "validateEmailConfirm" in script
    assert "The two passwords do not match." in route
    assert "The two email addresses do not match." in route


async def test_registration_rejects_mismatched_confirmation_fields(client):
    page = await client.get("/register")
    token = csrf(page.text)
    base = {
        "csrf": token, "agree_terms": "1",
        "email": "mismatch@example.test", "email_confirm": "other@example.test",
        "password": "Correct-Horse-9!", "confirm_password": "Correct-Horse-9!",
        "org_name": "Mismatch, UAB", "business_type": "shop",
        "location_name": "Shop",
    }
    response = await client.post("/register", data=base, follow_redirects=False)
    assert response.status_code == 400
    assert "The two email addresses do not match." in response.text

    page = await client.get("/register")
    base.update({
        "csrf": csrf(page.text), "email": "mismatch@example.test",
        "email_confirm": "mismatch@example.test",
        "confirm_password": "Different-Horse-9!",
    })
    response = await client.post("/register", data=base, follow_redirects=False)
    assert response.status_code == 400
    assert "The two passwords do not match." in response.text

    page = await client.get("/register")
    base.update({
        "csrf": csrf(page.text),
        "password": "all-lowercase-9!", "confirm_password": "all-lowercase-9!",
    })
    response = await client.post("/register", data=base, follow_redirects=False)
    assert response.status_code == 400
    assert "uppercase" in response.text


# --------------------------------------------------------------- slideshow
def test_hero_keeps_aria_caption_and_status_in_step():
    script = (ROOT / "app/static/hero.js").read_text(encoding="utf-8")
    landing = (ROOT / "app/templates/public/landing.html").read_text(encoding="utf-8")
    assert 'slides[n].setAttribute("aria-label", stepLabel)' in script
    assert 'caption.textContent = stepLabel' in script
    assert "if (statusEl) {" in script
    assert "show(index + 1, true)" in script
    assert "€9.00&nbsp;<span>" in landing
    assert "€19.00&nbsp;<span>" in landing
    assert "Auto-play on" in landing and "Auto-play off" in landing


# --------------------------------------------------------- dashboard tables
def test_dashboard_table_wrappers_and_scroll_styles():
    for name in ("transactions.html", "overview.html", "users.html",
                 "audit.html", "events.html", "kiosks.html", "locations.html"):
        html = (ROOT / "app/templates/dash" / name).read_text(encoding="utf-8")
        assert 'class="cfg-table-wrap"' in html, name
    for path in (ROOT / "app/templates/dash/transactions.html",
                 ROOT / "app/templates/dash/overview.html"):
        html = path.read_text(encoding="utf-8")
        assert 'tabindex="0"' in html and 'role="region"' in html
    css = (ROOT / "app/static/app.css").read_text(encoding="utf-8")
    assert ".page-app .cfg-table-wrap > .table-payments { min-width: 860px; }" in css
    assert ".page-app .table-users td:nth-child(1)" in css
    assert "scrollbar-color: #94A3B8 #EEF1F0" in css
