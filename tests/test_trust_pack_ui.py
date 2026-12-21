"""Trust pack Part A: never-pay-a-photo words, dead-end next steps and the
built-in EN/LT toggle (no translator script).

Public routes are exercised through the client; customer templates that
need a payment row are rendered directly with a fake row, which is the
same Jinja environment the routes use.
"""

import re
from datetime import datetime, timezone
from types import SimpleNamespace

from starlette.requests import Request

from app.settings import get_settings
from app.templating import templates

EN_RULE = "Never pay from a photo, printout or sticker of a QR code"
LT_RULE = "Niekada nemokėkite pagal QR kodo nuotrauką"


def render(name, path="/", query="", **context):
    scope = {
        "type": "http", "method": "GET", "path": path,
        "query_string": query.encode(), "headers": [],
    }
    request = Request(scope)
    context.setdefault("settings", get_settings())
    return templates.env.get_template(name).render(request=request, **context)


def fake_row(**overrides):
    row = SimpleNamespace(
        amount_minor=500, currency="EUR", description="Parking, 1 hour",
        ref="REF-123", context_type="parking_plate",
        context_label="Vehicle plate", context_value="ABC123",
        created_at=datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc),
    )
    for key, value in overrides.items():
        setattr(row, key, value)
    return row


def pay_form(query=""):
    return render(
        "pay/form.html", path="/pay/session", query=query,
        request_row=fake_row(),
        organisation=SimpleNamespace(id="ORG1", name="Evertas, UAB",
                                     logo_image=None),
        location=SimpleNamespace(name="Parking, Kaunas"),
        kiosk=SimpleNamespace(name="Kiosk 1"),
        session_seconds=300, key_map="{}",
    )


# ------------------------------------------------------------------ poster
async def test_poster_route_is_gone(client):
    page = await client.get("/poster", follow_redirects=False)
    assert page.status_code == 404
    safety = await client.get("/safety")
    assert safety.status_code == 200
    assert "poster" not in safety.text.lower()


# -------------------------------------------------------------- trust words
async def test_trust_rule_on_landing_safety_and_kiosk(client):
    for path in ("/", "/safety", "/kiosk/screen"):
        page = await client.get(path)
        assert page.status_code == 200, path
        assert EN_RULE in page.text, path
        assert "90 seconds" in page.text, path


def test_trust_rule_on_pay_form_before_the_pay_button():
    text = pay_form()
    assert EN_RULE in text
    assert text.index(EN_RULE) < text.index('id="paybutton"')


# ---------------------------------------------------------------- dead ends
DEAD_ENDS = [
    ("public/already.html", {}, "No second payment was taken"),
    ("public/expired.html", {}, "No payment was taken"),
    ("public/refused.html",
     {"line1": "This code is not genuine.", "line2": "Do not pay. Only scan a live code shown on the kiosk screen.",
      "reason": "bad-signature"}, "No payment was taken"),
    ("public/declined.html",
     {"request_row": fake_row(),
      "transaction": SimpleNamespace(reference="TXN-9")},
     "No payment was taken"),
    ("public/wrong_shop.html", {}, "No payment was taken"),
    ("errors/400.html", {"message": "That form has expired."}, "Next step"),
    ("errors/403.html", {}, "took no payment"),
    ("errors/404.html", {}, "no payment was taken"),
    ("errors/500.html", {"request_id": "req-42", "db_down": False}, "Next step"),
    ("errors/closed.html",
     {"organisation": SimpleNamespace(name="Evertas, UAB"),
      "is_owner": False, "csrf": ""}, "no payment was taken"),
]


def test_dead_ends_have_a_next_step_and_no_close_to_home():
    for name, context, money_line in DEAD_ENDS:
        text = render(name, path="/pay/session", **context)
        assert "Next step" in text, name
        assert money_line in text, name
        # The old dead-end buttons that dumped the customer on the home page.
        assert ">Close</a>" not in text, name
        assert ">Back</a>" not in text, name
        assert "Back to the home page" not in text, name


def test_result_has_next_step_reference_copy_and_no_done_to_home():
    text = render(
        "public/result.html", path="/pay/result/abc", query="t=tok",
        request_row=fake_row(),
        transaction=SimpleNamespace(reference="TXN-9"),
        organisation=SimpleNamespace(name="Evertas, UAB"),
        kiosk=SimpleNamespace(name="Kiosk 1"),
    )
    assert "Payment received" in text
    assert "Next step" in text
    assert "do not pay again" in text
    assert 'data-copy="TXN-9"' in text
    assert ">Done</a>" not in text
    assert "data-print" in text
    # The language toggle keeps the result token on the same page.
    assert "lang=lt&amp;t=tok" in text


def test_dead_end_reference_copy_only_when_a_reference_exists():
    with_ref = render(
        "public/declined.html", path="/pay/result/abc",
        request_row=fake_row(),
        transaction=SimpleNamespace(reference="TXN-9"),
    )
    assert 'data-copy="TXN-9"' in with_ref
    without_ref = render("public/expired.html", path="/pay/abc")
    assert "data-copy" not in without_ref
    error = render("errors/500.html", request_id="req-42", db_down=False)
    assert 'data-copy="req-42"' not in error
    assert "req-42" in error and "Error code" in error


# ------------------------------------------------------------- EN/LT toggle
async def test_lang_toggle_hidden_on_public_pages_until_translated(client):
    for path in ("/", "/how", "/safety", "/faq", "/privacy", "/terms"):
        page = await client.get(path, params={"lang": "lt"})
        assert page.status_code == 200, path
        assert '<html lang="lt">' in page.text, path
        assert 'class="lang-toggle"' not in page.text, path
    how = await client.get("/how", params={"lang": "lt"})
    assert "Niekada nemokėkite pagal QR kodo nuotrauką" in how.text
    # The pay page keeps its core EN/LT toggle.
    result = render(
        "public/result.html", path="/pay/result/abc", query="t=tok",
        request_row=fake_row(), transaction=SimpleNamespace(reference="TXN-9"),
        organisation=SimpleNamespace(name="Evertas, UAB"),
        kiosk=SimpleNamespace(name="Kiosk 1"),
    )
    assert "lang-toggle" in result
    landing = await client.get("/")
    assert '<html lang="en">' in landing.text
    assert 'class="lang-toggle"' not in landing.text
    assert LT_RULE not in landing.text
    lt_landing = await client.get("/", params={"lang": "lt"})
    assert LT_RULE in lt_landing.text
    # A made-up language falls back to English, never an error.
    bogus = await client.get("/", params={"lang": "xx"})
    assert bogus.status_code == 200
    assert '<html lang="en">' in bogus.text


async def test_lang_toggle_on_kiosk_and_pay_trust_lines(client):
    kiosk = await client.get("/kiosk/screen", params={"lang": "lt"})
    assert kiosk.status_code == 200
    assert LT_RULE in kiosk.text
    assert 'href="?lang=en"' in kiosk.text
    pay = pay_form(query="lang=lt")
    assert LT_RULE in pay
    assert "Mokėti 5.00 EUR" in pay
    # The plate is shown exactly as entered and marked never-translate;
    # it is not part of the toggle links.
    assert 'translate="no">ABC 123<' in pay
    toggle_hrefs = re.findall(r'href="([^"]*lang=[^"]*)"', pay)
    assert toggle_hrefs and all("ABC" not in href for href in toggle_hrefs)


def test_dead_end_lithuanian_refusal_copy():
    text = render(
        "public/refused.html", path="/pay/abc", query="lang=lt",
        line1="This code is not genuine.", line2="Do not pay. Only scan a live code shown on the kiosk screen.",
        reason="bad-signature",
    )
    assert "Šis kodas nėra tikras." in text
    assert "Kitas žingsnis" in text
    assert "Joks mokėjimas nebuvo paimtas" in text


# ------------------------------------------------- no translator script, ever
async def test_no_gtranslate_or_external_script_on_pay_or_auth(client):
    signin = await client.get("/signin")
    assert signin.status_code == 200
    for text in (pay_form(), pay_form(query="lang=lt"), signin.text):
        lowered = text.lower()
        assert "gtranslate" not in lowered
        assert "cdn.gtranslate" not in lowered
        assert not re.search(r'<script[^>]+src="https?://', text)
    # The sign-in page gets no language toggle either.
    assert "lang-toggle" not in signin.text
