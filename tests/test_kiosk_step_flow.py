"""Kiosk step flow: Details -> Amount/Confirm -> Scan -> Done, one
step at a time, compact pills/card, one short safety line + link.

The behaviour is driven for real in Node (tests/kiosk_step_harness.js,
a tiny DOM stub around app/static/kiosk.js); template and CSS shape
are asserted here.
"""

import json
import shutil
import subprocess
from pathlib import Path

import pytest
from starlette.requests import Request

from app.settings import get_settings
from app.templating import templates

ROOT = Path(__file__).resolve().parent.parent
SCREEN = (ROOT / "app/templates/kiosk/screen.html").read_text(encoding="utf-8")
JS = (ROOT / "app/static/kiosk.js").read_text(encoding="utf-8")
CSS = (ROOT / "app/static/app.css").read_text(encoding="utf-8")


def render(query=""):
    scope = {
        "type": "http", "method": "GET", "path": "/kiosk/screen",
        "query_string": query.encode(), "headers": [],
    }
    return templates.env.get_template("kiosk/screen.html").render(
        request=Request(scope), settings=get_settings()
    )


def test_step_flow_behaviour_in_node():
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not available")
    result = subprocess.run(
        [node, str(ROOT / "tests/kiosk_step_harness.js")],
        capture_output=True, text=True, timeout=60, cwd=ROOT,
    )
    assert result.returncode == 0, result.stderr
    checks = json.loads(result.stdout)
    assert len(checks) >= 30
    failed = [name for name, ok in checks.items() if not ok]
    assert failed == [], failed


def test_template_one_step_scaffolding():
    # Pills match the screens: details, amount, scan, done.
    for name in ("details", "amount", "scan", "done"):
        assert f'data-step-name="{name}"' in SCREEN
    assert "Details &amp; amount" not in SCREEN
    assert 'data-flow-step="loading"' in SCREEN
    # Step 1 action starts disabled; step 2 summary + Edit; sticky bar
    # starts disabled until an amount is chosen.
    assert 'id="context-continue"' in SCREEN and "disabled" in SCREEN
    assert 'id="context-summary"' in SCREEN
    assert 'id="context-edit"' in SCREEN
    assert 'id="step-scroll"' in SCREEN
    en = render()
    for word in (">Details<", ">Amount<", ">Scan<", ">Done<",
                 "Continue", "Edit", "Reconnect"):
        assert word in en, word
    lt = render("lang=lt")
    for word in (">Duomenys<", ">Suma<", ">Skenuoti<", ">Baigta<",
                 "Tęsti", "Keisti", "Prisijungti dar kartą"):
        assert word in lt, word


def test_try_again_only_on_code_panel_reconnect_elsewhere():
    # Exactly one Try again in the whole template, inside the code
    # panel (JS unhides it only for declined/expired).
    en, lt = render(), render("lang=lt")
    assert en.count("Try again") == 1
    assert lt.count("Bandyti dar kartą") == 1
    assert en.index("Try again") > en.index('id="code-panel"')
    assert 'id="kiosk-retry"' in SCREEN and "Reconnect" in SCREEN
    assert "{ tryAgain: true }" in JS
    assert "tryAgainBtn.hidden = !(options.tryAgain && lastIssue)" in JS


def test_one_short_safety_line_plus_link_no_disclaimer_clutter():
    en = render()
    # The never-pay-photo line appears once, with the 90 seconds.
    assert en.count(
        "Never pay from a photo, printout or sticker of a QR code") == 1
    assert "90 seconds" in en
    # No repeated no-phone / signed-code disclaimer blocks.
    assert "No phone?" not in en
    assert "Signed code" not in en
    assert "code-no-phone" not in SCREEN
    assert "kiosk-code-trust" not in SCREEN
    # Small footer Safety & privacy link, language carried.
    assert 'class="kiosk-safety-link" href="/safety"' in en
    assert "Safety &amp; privacy" in en
    lt = render("lang=lt")
    assert lt.count("Niekada nemokėkite pagal QR kodo nuotrauką") == 1
    assert "Neturite telefono?" not in lt
    assert 'href="/safety?lang=lt"' in lt
    assert "Saugumas ir privatumas" in lt
    # The line and link live in the choice-card footer, after the
    # action bar, not interrupting the step.
    assert en.index("kiosk-choice-footer") > en.index('id="show-code-bar"')


def test_plate_placeholder_countdown_seconds_and_bigger_qr():
    en = render()
    assert 'placeholder="AB 123 CD"' in en
    # One countdown only: the seconds number inside the ring.
    assert en.count('id="remaining"') == 1
    assert 'id="remaining">90</strong><small>s</small>' in en
    assert "countdown-text" not in en and "90 s left" not in en
    assert 'id="kiosk-name"' in en and "hidden" in en
    lt = render("lang=lt")
    assert "Liko 90 s" not in lt
    assert "countdownLeft" not in JS and "{n} s left" not in JS and "Liko {n} s" not in JS
    assert ".kiosk-countdown-text" not in CSS
    assert "width: min(38vh, 380px, 80vw)" in CSS
    # Language switch stays visible on the code steps; paid marks Done.
    assert '.kiosk[data-phase="code"] .kiosk-lang { display: inline-flex; }' in CSS
    assert '.kiosk .qr-box[hidden] { display: none !important; }' in CSS
    assert 'options.paid ? "done" : "scan"' in JS


def test_compact_pills_and_card_css():
    # Wizard step styles are scoped: they cannot inflate the pills.
    assert ".kiosk-wizard .kiosk-step {" in CSS
    assert "\n.kiosk-step { padding: 20px 0;" not in CSS
    # Pills: one nowrap row, scoped, current/done states.
    assert ".page-kiosk-screen .kiosk-steps {" in CSS
    assert "flex-wrap: nowrap" in CSS
    assert ".kiosk-steps .kiosk-step.is-current" in CSS
    assert ".kiosk-steps .kiosk-step.is-done" in CSS
    # Card fits the viewport; only the step body scrolls; the action
    # bar stays visible; hidden always wins over flex/grid displays.
    assert ".page-kiosk-screen [hidden] { display: none !important; }" in CSS
    assert ".page-kiosk-screen .kiosk-step-scroll {" in CSS
    assert "overflow-y: auto" in CSS
    assert ".page-kiosk-screen .kiosk-action-bar {" in CSS
    assert "position: sticky" in CSS
    # Touch keys stay at least 48px, including on short screens.
    assert ".page-kiosk-screen .kiosk-context-key {" in CSS
    assert "min-height: 52px" in CSS
    assert "min-height: 48px" in CSS
    # Phone: kiosk name pill drops out instead of overlapping.
    assert ".page-kiosk-screen .kiosk-name { display: none; }" in CSS


def test_kiosk_fit_css_not_trapped_in_a_media_query():
    # Regression: a merge dropped the closing brace of the dashboard
    # save-bar media query, so every kiosk rule after it (the whole
    # step flow) only applied under 720px wide. On a tablet or laptop
    # the old layout showed: heading below the card, keypad cut off.
    assert CSS.count("{") == CSS.count("}")
    save_bar = CSS.index("@media (max-width: 720px) {\n  /* The save bar")
    ux_pass = CSS.index("kiosk/phone UX pass")
    assert "\n}\n" in CSS[save_bar:ux_pass]
    # Fit tiers: compact under 900px tall, left-rail short landscape.
    assert "@media (max-height: 900px)" in CSS
    assert "@media (min-width: 700px) and (max-height: 560px)" in CSS
    assert '"label scroll" "hint scroll" "action scroll"' in CSS
    # The empty QR box goes with the hidden code image, so declined /
    # paid / scanned actions are never pushed off the screen.
    assert ".qr-box:has(#qr[hidden]) { display: none; }" in CSS
    # Cache-busted assets: a browser holding the old stylesheet or
    # script must not mix it with the new step markup.
    base = (ROOT / "app/templates/base.html").read_text(encoding="utf-8")
    connect = (ROOT / "app/templates/kiosk/connect.html").read_text(
        encoding="utf-8")
    assert "/static/app.css?v=75" in base
    assert "/static/kiosk.js?v=30" in SCREEN
    assert "/static/kiosk.js?v=30" in connect
