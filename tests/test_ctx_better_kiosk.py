"""Kiosk context, better flow: select-then-confirm, touch keyboards,
scanned/paid/retry states. Template + JS assertions, plus the issue
flow the new screen drives (context summary description, scanned
status for hiding the QR, reissue with the same details for Try again).
"""

import re
from pathlib import Path

from conftest import enrol_kiosk, first_location, form_csrf, kiosk_headers, make_org, signin

ROOT = Path(__file__).resolve().parent.parent
SCREEN = (ROOT / "app/templates/kiosk/screen.html").read_text()
JS = (ROOT / "app/static/kiosk.js").read_text()
CSS = (ROOT / "app/static/app.css").read_text()


def test_steps_and_sticky_confirm_in_template():
    # One pill per screen now: Details, Amount, Scan, Done.
    for name in ("details", "amount", "scan", "done"):
        assert f'data-step-name="{name}"' in SCREEN
    assert "Details &amp; amount" not in SCREEN
    assert 'id="show-code-bar"' in SCREEN
    assert 'id="show-code-summary"' in SCREEN
    assert "Show QR code" in SCREEN and "Rodyti QR kodą" in SCREEN
    # the old instant-issue buttons are gone
    assert "confirm-fixed" not in SCREEN
    assert "keypad-go" not in SCREEN


def test_touch_keyboard_scaffolding_and_privacy_line():
    # readonly + inputmode none: no OS keyboard over the amounts
    assert 'id="context-value"' in SCREEN
    assert "readonly" in SCREEN and 'inputmode="none"' in SCREEN
    assert 'id="context-keys"' in SCREEN
    assert 'id="context-privacy"' in SCREEN
    for line in (
        "Used only to match this payment to your car.",
        "Used only to match this payment to your order.",
        "Used only to match this payment to your table.",
    ):
        assert line in JS


def test_headings_by_context_type():
    for heading in ("Pay for parking", "Pay for your order", "Pay for your table"):
        assert heading in JS


def test_preset_tap_selects_and_sticky_bar_issues():
    # preset click handler selects, never creates
    handler = re.search(
        r'data-preset-index.*?addEventListener\("click", function \(\) \{(.*?)\}\);',
        JS, re.S,
    )
    assert handler is not None
    assert "selected =" in handler.group(1)
    assert "createCode" not in handler.group(1)
    assert "aria-pressed" in JS and "is-selected" in JS
    # the one issuing button repeats amount, summary repeats context
    assert 't("showQr") + " · " + money(sel.amount_minor)' in JS
    assert "contextSummaryText()" in JS
    assert ".kiosk-show-bar" in CSS and "position: sticky" in CSS
    assert ".kiosk-choice.is-selected" in CSS


def test_touch_keyboards_plate_numeric_custom():
    # plate ABC|123 toggle with auto-switch after three letters
    assert '"ABC"' in JS and '"123"' in JS
    assert '/^[A-Z]{3}$/.test(value) && plateMode === "letters"' in JS
    assert 'plateMode = "digits"' in JS
    # order/table numeric pad, custom generic A-Z 0-9 hyphen
    assert 'type === "order_number" || type === "table"' in JS
    assert '"ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-"' in JS
    assert ".kiosk-context-grid.is-letters" in CSS
    assert ".kiosk-context-grid.is-digits" in CSS


def test_reason_hidden_when_context_configured():
    assert 'id="reason-wrap"' in SCREEN
    assert "reasonWrap.hidden = contextRequired()" in JS
    # keypad description becomes the context summary instead
    assert "contextRequired() ? canonicalContextSummary() : reason" in JS


def test_creating_state_locks_buttons():
    assert '"Creating your code…"' in JS
    assert 'choicePanel.setAttribute("aria-busy"' in JS
    assert "button.disabled = locked" in JS


def test_scanned_hides_qr_and_says_finish_on_phone():
    scanned = re.search(
        r'status === "scanned" \|\| status === "paying"\) \{(.*?)\} else if',
        JS, re.S,
    )
    assert scanned is not None
    body = scanned.group(1)
    assert "qrEl.hidden = true" in body
    assert "clockEl.hidden = true" in body
    assert 't("finishPhone")' in body


def test_paid_big_check_summary_done_autoclear_never_prefill():
    assert 'id="paid-check"' in SCREEN
    assert 'id="code-summary"' in SCREEN
    assert '"Payment received"' in JS
    assert 't("done"), 13, { paid: true }' in JS
    # summary is context · amount
    assert 'current.context_display_value + " · "' in JS
    # paid drops the try-again copy; showChoices clears selection/context
    assert "lastIssue = null" in JS
    assert "selected = null" in JS
    assert ".kiosk-paid-check" in CSS


def test_declined_expired_try_again_preserves_next_customer_clears():
    assert 'id="try-again"' in SCREEN
    assert "Try again" in SCREEN
    assert "{ tryAgain: true }" in JS
    # try again restores context + amount, then issues a fresh code
    assert "contextInput.value = issue.contextDisplayValue" in JS
    assert "createCode(issue.amount_minor, issue.description" in JS
    assert 't("nextCustomer"), 20, { tryAgain: true }' in JS


async def _parking_kiosk(client):
    await make_org()
    await signin(client)
    location_id = await first_location(client)
    kiosk_id, secret = await enrol_kiosk(client, location_id)
    token = await form_csrf(client, f"/app/kiosks/{kiosk_id}")
    response = await client.post(
        f"/app/kiosks/{kiosk_id}/settings",
        data={"csrf": token, "amount_mode": "customer",
              "context_type": "parking_plate", "context_label": ""},
    )
    assert response.status_code == 303, response.text
    return kiosk_id, secret


async def test_issue_flow_context_summary_scanned_and_reissue(client):
    kiosk_id, secret = await _parking_kiosk(client)
    headers = kiosk_headers(kiosk_id, secret)

    # what the sticky bar sends from the keypad path
    issued = await client.post(
        "/kiosk/api/codes", headers=headers,
        json={"amount_minor": 500, "currency": "EUR",
              "description": "Vehicle plate ABC 123", "context_value": "ABC 123"},
    )
    assert issued.status_code == 200, issued.text
    data = issued.json()
    assert data["context_display_value"] == "ABC 123"
    assert data["context_label"] == "Vehicle plate"

    # before scan: waiting; after the phone opens it: scanned, so the
    # kiosk can hide the QR ("Finish on your phone")
    status = await client.get(
        f"/kiosk/api/codes/{data['request_id']}/status", headers=headers)
    assert status.json()["status"] == "issued"
    scan = await client.get(data["address"], follow_redirects=False)
    assert scan.status_code == 303, scan.text
    status = await client.get(
        f"/kiosk/api/codes/{data['request_id']}/status", headers=headers)
    assert status.json()["status"] in ("scanned", "paying")
    assert status.json()["context_display_value"] == "ABC 123"

    # Try again after decline/expiry: same amount + context, fresh code.
    # The first code must be terminal first -- a second live code for
    # the same plate is now blocked as a duplicate -- so cancel it the
    # way Back on the kiosk screen does.
    cancelled = await client.post(
        f"/kiosk/api/codes/{data['request_id']}/cancel", json={}, headers=headers)
    assert cancelled.status_code == 200, cancelled.text
    again = await client.post(
        "/kiosk/api/codes", headers=headers,
        json={"amount_minor": 500, "currency": "EUR",
              "description": "Vehicle plate ABC 123", "context_value": "ABC 123"},
    )
    assert again.status_code == 200, again.text
    assert again.json()["request_id"] != data["request_id"]
    assert again.json()["context_display_value"] == "ABC 123"


def test_print_job_context_wording_and_keyboard():
    # Print shop wording: clear heading, example, help and purpose, while
    # the custom keyboard keeps every valid character (letters, digits, -).
    assert 'headingPrint: "Pay for printing"' in JS
    assert 'privacyPrint: "Used only to match this payment to your print job."' in JS
    assert 'hintContextThenAmountPrint: "Enter the print job name or code, then choose the amount."' in JS
    assert 'hintPrintJob:' in JS and "P-042" in JS
    assert 'problemPrint:' in JS and "P-042" in JS
    assert 'chars("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-")' in JS
