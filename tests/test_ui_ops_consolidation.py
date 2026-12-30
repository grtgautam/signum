"""Disclaimer consolidation: main screens carry one short line + links;
the full wording lives once on Safety / Privacy. Ops keeps its full
scope/methodology wording, collapsed behind <details> summaries."""

from pathlib import Path

from conftest import make_org, signin

from app.db import SessionLocal
from app.models import User

EN_RULE = "Never pay from a photo, printout or sticker of a QR code"
LT_RULE = "Niekada nemokėkite pagal QR kodo nuotrauką"


async def test_main_screens_one_short_line_plus_links(client):
    for path in ("/", "/how", "/faq"):
        page = await client.get(path)
        assert page.status_code == 200, path
        # Short line keeps the rule itself; footer links Safety and Privacy once.
        assert EN_RULE in page.text, path
        assert 'class="short-note"' in page.text, path
        assert 'href="/safety"' in page.text, path
        assert 'href="/privacy"' in page.text, path
        # The full trust block no longer repeats on these screens.
        assert 'class="trust-rule"' not in page.text, path
        assert "tell the staff" not in page.text, path
        # One short note line: the never-pay rule; no simulated repeat there.
        short = page.text.split('class="short-note"', 1)[1].split("</p>", 1)[0]
        assert "simulated" not in short.lower(), path
    home = await client.get("/")
    assert "Demo system — payments are simulated." in home.text
    lt = await client.get("/how", params={"lang": "lt"})
    assert LT_RULE in lt.text
    lt_short = lt.text.split('class="short-note"', 1)[1].split("</p>", 1)[0]
    assert "Mokėjimai imituojami" not in lt_short


async def test_safety_and_privacy_hold_the_full_wording(client):
    safety = await client.get("/safety")
    assert 'class="trust-rule" id="never-pay"' in safety.text
    assert 'id="limit"' in safety.text
    assert 'id="no-card-data"' in safety.text
    assert EN_RULE in safety.text
    assert "tell the staff" not in safety.text

    privacy = await client.get("/privacy")
    assert 'id="limits"' in privacy.text
    assert "Limits of this demo" in privacy.text
    assert "No billing" in privacy.text
    assert "Operator view" in privacy.text
    assert "named organisation totals and details" in privacy.text
    assert "never shows payer data" in privacy.text
    assert 'href="/safety#limit"' in privacy.text


async def test_footer_is_one_short_line(client):
    for path in ("/", "/how", "/safety", "/faq", "/privacy", "/terms"):
        page = await client.get(path)
        bottom = page.text.split("lp-footer-bottom", 1)[1]
        assert bottom.count("<p>") == 1, path
        assert "Payments simulated" in bottom, path
        assert EN_RULE not in bottom, path


async def test_poster_route_is_gone(client):
    response = await client.get("/poster", follow_redirects=False)
    assert response.status_code == 404
    assert "location" not in response.headers
    page = await client.get("/safety")
    assert page.status_code == 200
    assert "poster" not in page.text.lower()


async def test_ops_short_line_and_collapsed_detail(client):
    org = await make_org(email="ops-ui@example.test", org_name="Ops UI, UAB")
    async with SessionLocal() as session:
        user = await session.get(User, org["user_id"])
        user.is_operator = True
        await session.commit()
    await signin(client, "ops-ui@example.test")
    page = await client.get("/ops")
    assert page.status_code == 200
    text = page.text
    # Operator exemption and simulated scope line stay honest and short.
    assert "simulated" in text.lower()
    assert "Operator exemption:" in text
    assert 'href="/privacy#limits"' in text
    assert 'class="ops-details"' in text
    assert "Pricing proposal, in full" in text
    assert "named organisation totals only" in text
    assert "not connected yet" in text.lower()
    assert "Codes/month" not in text
    assert "SLA" not in text
    assert "overage" not in text.lower()
    assert "most popular" not in text.lower()
    assert "Longer data retention" not in text
    assert "Priority support" not in text
    assert "ops.signin" not in text
    assert 'href="/" class="wordmark"' in text or 'class="wordmark" href="/"' in text


def test_short_note_and_ops_details_css_present():
    css = Path("app/static/app.css").read_text(encoding="utf-8")
    assert ".short-note" in css
    assert ".ops-details" in css
    # Mobile header: nav must not wrap word-by-word beside the toggle.
    assert ".lp-nav a { white-space: nowrap; }" in css
