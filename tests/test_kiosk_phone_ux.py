"""Kiosk/phone UX pass: complete built-in LT on kiosk + phone, slim
header with sticky Pay/Not-mine, unknown-outcome words, receipt
staff/copy/seconds, dead-end copy, kiosk declined/expired Edit details,
scanned/offline big reference, clean out-of-service, headings/focus/
aria-current/48px targets, keyboard Clear all + cents/max, loading/
retry/no-phone, trimmed QR text and no unused font preloads.

Templates are rendered directly (same Jinja env as the routes); the
language carry is also exercised end to end through the QR endpoint.
"""

import re
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

from starlette.requests import Request

from app.settings import get_settings
from app.templating import templates
from conftest import enrol_kiosk, first_location, issue_code, make_org, signin

ROOT = Path(__file__).resolve().parent.parent
KIOSK_JS = (ROOT / "app/static/kiosk.js").read_text(encoding="utf-8")
PAY_JS = (ROOT / "app/static/pay.js").read_text(encoding="utf-8")
PAY_CSS = (ROOT / "app/static/pay.css").read_text(encoding="utf-8")
APP_CSS = (ROOT / "app/static/app.css").read_text(encoding="utf-8")
SCREEN = (ROOT / "app/templates/kiosk/screen.html").read_text(encoding="utf-8")


def render(name, path="/", query="", **context):
    scope = {
        "type": "http", "method": "GET", "path": path,
        "query_string": query.encode(), "headers": [],
    }
    context.setdefault("settings", get_settings())
    return templates.env.get_template(name).render(
        request=Request(scope), **context
    )


def fake_row(**overrides):
    row = SimpleNamespace(
        amount_minor=500, currency="EUR", description="Vehicle plate ABC 123",
        ref="REF-123", context_type="parking_plate",
        context_label="Vehicle plate", context_value="ABC123",
        created_at=datetime(2026, 12, 19, 12, 0, 5, tzinfo=timezone.utc),
    )
    for key, value in overrides.items():
        setattr(row, key, value)
    return row


ORG = SimpleNamespace(id="ORG1", name="Evertas, UAB", logo_image=None)
LOC = SimpleNamespace(name="Parking, Kaunas")
KIOSK = SimpleNamespace(name="Kiosk 1")
TXN = SimpleNamespace(
    reference="TXN-9",
    created_at=datetime(2026, 12, 19, 12, 1, 7, tzinfo=timezone.utc),
)


def pay_form(query=""):
    return render(
        "pay/form.html", path="/pay/session", query=query,
        request_row=fake_row(), organisation=ORG, location=LOC, kiosk=KIOSK,
        org_initials="EV",
        context_question="Vehicle plate ABC 123 — is this your car?",
        session_seconds=300, session_expires_at="", countdown_text="5:00",
        key_map="{}",
    )


# ------------------------------------------------------------- phone form
def test_phone_slim_header_sticky_decisions_and_h1():
    text = pay_form()
    assert '<h1 class="pay-title">' in text
    assert "Paying to" in text and "Evertas, UAB, Parking, Kaunas" in text
    assert 'class="pay-header"' in text
    assert "lp-header" not in text and "lp-nav" not in text
    assert "Sign in" not in text
    # Pay and This-is-not-mine together in the sticky bar, in that order.
    bar = text.split('class="pay-sticky-bar"')[1]
    assert bar.index('id="paybutton"') < bar.index('id="cancelbutton"')
    assert "position: sticky" in PAY_CSS and ".pay-sticky-bar" in PAY_CSS
    # Unknown-outcome words are on the page, hidden until Pay stalls.
    assert 'id="pay-unknown"' in text and "do not know yet" in text
    assert "pay-unknown" in PAY_JS and "6000" in PAY_JS


def test_phone_form_lithuanian_complete():
    text = pay_form(query="lang=lt")
    for lt in (
        "Mokama", "Evertas, UAB, Parking, Kaunas", "Ar tai jūsų automobilis?",
        "Tai ne mano", "Mokėti €5.00 (demo)", "Mokėjimo kodas",
        "Likęs laikas mokėti", "Kaip patikrinti", "Patikra naršyklėje",
        "Dar nežinome, ar mokėjimas pavyko", "Programėlės nereikia",
        'action="/pay/session/pay?lang=lt"',
        'action="/pay/session/cancel?lang=lt"',
    ):
        assert lt in text, lt
    for en in (
        "Check before you pay", "This is not mine", "Browser check",
        "Server verified", "Is this your car", "Time left to pay",
    ):
        assert en not in text, en
    assert '<html lang="lt">' in text


def test_pay_pages_preload_only_used_font():
    for text in (pay_form(), pay_form(query="lang=lt")):
        assert "plus-jakarta" not in text.lower()
        assert "jetbrains-mono" not in text.lower()
        assert "InterVariable.woff2" in text


# ------------------------------------------------- receipt / dead ends
def test_receipt_staff_copy_seconds_no_done_home():
    text = render(
        "pay/result.html", path="/pay/result/x", query="t=tok",
        request_row=fake_row(), organisation=ORG, location=LOC, kiosk=KIOSK,
        org_initials="EV", transaction=TXN, receipt_minutes_left=9,
    )
    assert "keep payment code" in text
    assert 'data-copy="TXN-9"' in text and "Copy payment code" in text
    # Payment time carries seconds.
    assert re.search(r"Payment time</dt><dd>[^<]*\d{2}:\d{2}:\d{2}</dd>", text)
    assert ">Done</a>" not in text
    lt = render(
        "pay/result.html", path="/pay/result/x", query="t=tok&lang=lt",
        request_row=fake_row(), organisation=ORG, location=LOC, kiosk=KIOSK,
        org_initials="EV", transaction=TXN, receipt_minutes_left=9,
    )
    for word in ("Mokėjimas gautas", "Kopijuoti mokėjimo kodą", "Mokėjimo laikas",
                 "išsaugokite šį kvitą", "Išsaugoti / spausdinti kvitą"):
        assert word in lt, word
    assert "Payment received" not in lt


def test_declined_cancelled_copy_ref_no_close_true_kiosk_line():
    declined = render(
        "pay/declined.html", path="/pay/result/x", request_row=fake_row(),
        organisation=ORG, location=LOC, kiosk=KIOSK, transaction=TXN,
    )
    cancelled = render(
        "pay/cancelled.html", path="/pay/session/cancel",
        request_row=fake_row(), organisation=ORG, location=LOC, kiosk=KIOSK,
    )
    for text in (declined, cancelled):
        assert ">Close</a>" not in text
        assert "data-copy=" in text and "Copy payment code" in text
        assert "How to check a code" in text
    # The old false line said the kiosk would show the code as expired.
    assert "show this code as expired" not in cancelled
    assert "show this payment as cancelled" in cancelled
    lt = render(
        "pay/cancelled.html", path="/pay/session/cancel", query="lang=lt",
        request_row=fake_row(), organisation=ORG, location=LOC, kiosk=KIOSK,
    )
    assert "Mokėjimas atšauktas." in lt and "Kopijuoti mokėjimo kodą" in lt
    assert "Payment cancelled" not in lt


def test_refused_lithuanian_h1_unknown_outcome_no_close():
    for detail in ("expired", "second-phone", "already-paid",
                   "already-declined", "session-timeout", "cancelled",
                   "already-started", "used", "bad-signature", "changed",
                   "inactive", "closed", "unknown", "already-handled"):
        text = render(
            "pay/refused.html", path="/pay/abc", query="lang=lt",
            detail=detail, line1="EN line one", line2="EN line two",
        )
        assert "<h1" in text, detail
        assert "EN line one" not in text, detail
        assert ">Close</a>" not in text, detail
        assert "Kitas žingsnis" in text, detail
    started = render(
        "pay/refused.html", path="/pay/abc", detail="already-started",
        line1="This payment has already started.", line2="Do not pay again.",
    )
    assert "final result is not known yet" in started
    assert "Do not pay again" in started


# ------------------------------------------------------------------ kiosk
def test_kiosk_template_headings_steps_edit_retry_no_phone():
    assert '<h1 class="kiosk-label" id="mode-label"' in SCREEN
    assert 'id="code-heading"' in SCREEN
    assert 'data-step-name="details"' in SCREEN
    assert 'id="edit-details"' in SCREEN and "Edit details" in SCREEN
    assert 'id="kiosk-retry"' in SCREEN
    # One short safety line + link instead of disclaimer blocks.
    assert "No phone?" not in SCREEN
    assert "Safety &amp; privacy" in SCREEN
    assert "Loading the amounts…" in SCREEN
    # Duplicate expiry/one-use text trimmed from the code panel.
    assert "kiosk-expiry" not in SCREEN
    assert "valid once, for 90 seconds" not in SCREEN
    lt = render("kiosk/screen.html", path="/kiosk/screen", query="lang=lt")
    for word in ("Duomenys", "Skenuoti", "Keisti duomenis",
                 "Saugumas ir privatumas", "Kraunama…", "Išvalyti viską"):
        assert word in lt, word


def test_kiosk_js_lithuanian_and_states():
    # Complete LT dictionary + server-error mapping, built-in only.
    assert "Mokėjimas atmestas" in KIOSK_JS
    assert "Pinigai nebuvo paimti" in KIOSK_JS  # declined/expired no-money
    assert "serverText" in KIOSK_JS
    assert "gtranslate" not in KIOSK_JS.lower()
    # Declined/expired offer Edit details as well as Try again.
    assert "editBtn.hidden = !(options.tryAgain && lastIssue)" in KIOSK_JS
    assert "restoreIssue(lastIssue)" in KIOSK_JS
    assert 't("hintEdit")' in KIOSK_JS
    # Scanned/offline: big reference (CSS) + ask staff with the reference.
    assert 'fmt("finishPhoneStaff"' in KIOSK_JS
    assert 'fmt("offlineNote"' in KIOSK_JS
    assert "do not know yet if this payment went through" in KIOSK_JS
    for state in ("scanned", "offline", "declined", "expired"):
        assert f'.kiosk[data-state="{state}"] .kiosk-ref' in APP_CSS
    # Out of service clean + loading/retry + language snapshot.
    assert '.kiosk[data-state="disabled"] .kiosk-steps' in APP_CSS
    assert "restoreLangSnapshot" in KIOSK_JS
    assert "saveLangSnapshot" in KIOSK_JS
    assert "retryBtn.hidden = false" in KIOSK_JS
    # aria-current steps + focus management.
    assert 'chip.setAttribute("aria-current", "step")' in KIOSK_JS
    assert "codeHeading.focus()" in KIOSK_JS
    assert "labelEl.focus()" in KIOSK_JS


def test_kiosk_keyboard_clear_all_and_amount_cents_max():
    # Clear all on every context keyboard and the amount keypad.
    assert KIOSK_JS.count('t("clearAll")') >= 3
    assert 'data-key="clear"' in SCREEN
    assert 'key === "clear"' in KIOSK_JS
    # Cents explanation + maximum, and typing stops at the maximum.
    assert "Type cents: 500 = €5.00." in KIOSK_JS
    assert "Įveskite centus: 500 = €5.00." in KIOSK_JS
    assert 'id="keypad-hint"' in SCREEN
    assert "amountCap()" in KIOSK_JS
    assert 'fmt("maxAmount"' in KIOSK_JS


def test_targets_focus_placeholder_contrast():
    assert "min-height: 48px" in APP_CSS
    assert ".lang-toggle a" in APP_CSS
    assert "min-width: 48px; min-height: 48px" in PAY_CSS
    assert ":focus-visible" in PAY_CSS and "outline: 3px" in PAY_CSS
    assert ".kiosk-context input::placeholder { color: var(--muted); }" in APP_CSS
    assert "#9AA5B1" not in APP_CSS.split("kiosk/phone UX pass")[1]


def test_language_carry_client_side():
    # Kiosk asks the QR endpoint for lt; pay.js carries it from the
    # fragment and then in sessionStorage for the result pages.
    assert '"&lang=lt"' in KIOSK_JS
    assert "signum-lang" in PAY_JS
    assert "sessionStorage" in PAY_JS
    assert 'address.searchParams.get("lang") === "lt"' in PAY_JS


# ------------------------------------------------------------- end to end
async def test_qr_carries_lang_hint_and_phone_opens_lithuanian(client):
    await make_org()
    await signin(client)
    kiosk_id, secret = await enrol_kiosk(client, await first_location(client))
    data = await issue_code(client, kiosk_id, secret)

    qr_en = await client.get(data["qr_svg_url"])
    qr_lt = await client.get(data["qr_svg_url"] + "&lang=lt")
    qr_bogus = await client.get(data["qr_svg_url"] + "&lang=xx")
    assert qr_en.status_code == qr_lt.status_code == 200
    # The lt address is longer, so the drawn code differs; a bogus
    # language changes nothing.
    assert qr_lt.text != qr_en.text
    assert qr_bogus.text == qr_en.text

    opened = await client.get(
        data["address"] + "?lang=lt", follow_redirects=False
    )
    assert opened.status_code == 303
    # The scan redirect itself carries the language, so the phone
    # opens in Lithuanian without a JavaScript reload.
    assert opened.headers["location"].startswith("/pay/session?lang=lt#u=")
    form = await client.get("/pay/session?lang=lt")
    assert form.status_code == 200
    assert "Mokama" in form.text
    assert "Tai ne mano" in form.text

    paid = await client.post(
        "/pay/session/pay?lang=lt", follow_redirects=False
    )
    assert paid.status_code == 303
    receipt = await client.get(paid.headers["location"] + "&lang=lt")
    assert receipt.status_code == 200
    assert "Mokėjimas gautas" in receipt.text
    assert "Kopijuoti mokėjimo kodą" in receipt.text
    assert re.search(r"Mokėjimo laikas</dt><dd>[^<]*\d{2}:\d{2}:\d{2}</dd>",
                     receipt.text)
