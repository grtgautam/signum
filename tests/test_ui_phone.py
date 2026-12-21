"""Phone pay / receipt / dead ends: one trust line, no disclaimer clutter.

Rendered directly with a fake row (same Jinja env the routes use), like
test_trust_pack_ui. The check (payee, amount, context) comes first, Pay
stays in the sticky bar with the one simulated note, and no page repeats
the demo banner, the full trust block or rows already said above.
"""

from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

from starlette.requests import Request

from app.settings import get_settings
from app.templating import templates

TRUST = "Never pay from a photo, printout or sticker of a QR code."


def render(name, path="/pay/session", query="", **context):
    request = Request({
        "type": "http", "method": "GET", "path": path,
        "query_string": query.encode(), "headers": [],
    })
    context.setdefault("settings", get_settings())
    return templates.env.get_template(name).render(request=request, **context)


def row(**overrides):
    base = SimpleNamespace(
        amount_minor=500, currency="EUR", description="Parking, 1 hour",
        ref="REF-123", context_type="parking_plate",
        context_label="Vehicle plate", context_value="ABC123",
        created_at=datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc),
    )
    for key, value in overrides.items():
        setattr(base, key, value)
    return base


ORG = SimpleNamespace(id="ORG1", name="Evertas, UAB", logo_image=None)
LOC = SimpleNamespace(name="Parking, Kaunas")
KIOSK = SimpleNamespace(name="Kiosk 2")
TXN = SimpleNamespace(
    reference="TXN-9",
    created_at=datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc),
)


def pay_form(query=""):
    return render(
        "pay/form.html", query=query, request_row=row(), organisation=ORG,
        location=LOC, kiosk=KIOSK, org_initials="EU", session_seconds=272,
        countdown_text="4:32", session_expires_at="", key_map="{}",
        context_question="Vehicle plate ABC 123 — is this your car?",
    )


def test_pay_form_check_first_one_trust_line_no_banner():
    text = pay_form()
    # Check first: payee, amount, context question, then the decisions.
    markers = ["Paying to", "Evertas, UAB, Parking, Kaunas", "pay-amount-huge",
               "Vehicle plate", "pay-plate-value", "ABC 123",
               "Is this your car?", "pay-verified-line", "How to check",
               TRUST, 'id="paybutton"', 'id="cancelbutton"']
    positions = [text.index(m) for m in markers]
    assert positions == sorted(positions)
    # One trust line + link, not the full trust block.
    assert text.count(TRUST) == 1
    assert 'href="/safety">How to check a code</a>' in text
    assert "trust-rule" not in text
    # Simulated said once in the sticky bar (plus the button label),
    # no demo banner and no demo paragraph under the bar.
    assert "demo-banner" not in text and "Demo build" not in text
    assert text.count("Simulated payment — no money moves.") == 1
    assert text.index("pay-sticky-bar") < text.index(
        "Simulated payment — no money moves.")
    # The plate is shown once, large, with its question.
    assert text.count("ABC 123") == 1
    assert text.count("Server verified") == 1
    assert text.count("Browser check (advisory)") == 1
    assert 'id="pay-check-details"' in text
    assert "Not mine" in text


def test_display_name_capitalises_names_and_keeps_acronyms():
    from app.templating import display_name

    assert display_name("akropolis") == "Akropolis"
    assert display_name("parking, kaunas") == "Parking, Kaunas"
    assert display_name("Evertas, UAB") == "Evertas, UAB"
    assert display_name("") == ""
    text = render(
        "pay/form.html", request_row=row(),
        organisation=SimpleNamespace(id="ORG1", name="akropolis", logo_image=None),
        location=SimpleNamespace(name="parking, kaunas"), kiosk=KIOSK,
        org_initials="AK", session_seconds=272, countdown_text="4:32",
        session_expires_at="", key_map="{}",
    )
    assert "Paying to" in text
    assert '<span translate="no">Akropolis, Parking, Kaunas</span>' in text


def test_pay_form_lt_trust_line_and_simulated_once():
    text = pay_form(query="lang=lt")
    assert "Niekada nemokėkite pagal QR kodo nuotrauką" in text
    assert 'href="/safety?lang=lt"' in text
    assert text.count("Imituojamas mokėjimas — pinigai nejuda.") == 1
    assert "Demonstracinė versija" not in text


def test_receipt_clear_no_duplicate_rows_or_banner():
    text = render(
        "pay/result.html", path="/pay/result/x", query="t=tok",
        request_row=row(), organisation=ORG, location=LOC, kiosk=KIOSK,
        org_initials="EU", transaction=TXN, receipt_minutes_left=14,
    )
    assert "Payment received" in text and "5.00 EUR" in text
    assert "demo-banner" not in text and "Demo build" not in text
    # Payee/place said once, in the kicker above the amount.
    assert "Paid to" not in text  # org/place only in the kicker (+ share text)
    # Once visibly in the foot; the share text carries it too.
    assert text.count("Simulated payment — no money moves.") == 2
    assert "Check the kiosk screen shows" in text
    assert "Copy reference" in text and "Save / print receipt" in text


def test_dead_ends_one_trust_line_no_banner():
    pages = [
        render("pay/refused.html", detail="expired",
               line1="The code has expired.",
               line2="Go back to the kiosk screen and get a new code."),
        render("pay/cancelled.html", request_row=row(), organisation=ORG,
               location=LOC, kiosk=KIOSK),
        render("pay/declined.html", request_row=row(), organisation=ORG,
               location=LOC, kiosk=KIOSK, transaction=TXN),
    ]
    for text in pages:
        assert text.count(TRUST) == 1
        assert 'href="/safety">How to check a code</a>' in text
        assert "demo-banner" not in text and "Demo build" not in text
        assert "Next step" in text
    # Every customer pay page keeps the same simulated-payment note.
    for text in pages:
        assert "Simulated payment — no money moves." in text
    # Refused: the specific reason is the heading, said once.
    assert "<h1" in pages[0] and pages[0].count("The code has expired.") == 1
    assert "No payment was taken from this phone." in pages[0]
    assert "There is no payment control on this page." in pages[0]
    # Cancelled/declined: payee and place in one row, not three.
    for text in pages[1:]:
        assert text.count("Evertas, UAB") == 1
        assert "Parking, Kaunas · Kiosk 2" in text


def test_pay_css_sticky_and_trust_line():
    css = Path("app/static/pay.css").read_text(encoding="utf-8")
    assert ".pay-sticky-bar" in css and "position: sticky" in css
    assert ".pay-trust-line" in css and ".pay-simulated-line" in css
    for name in ("form", "result", "refused", "cancelled", "declined"):
        html = Path(f"app/templates/pay/{name}.html").read_text(
            encoding="utf-8")
        assert "/static/pay.css?v=3" in html, name
