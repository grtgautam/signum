"""The kiosk screen shows no code until an amount has been chosen.

The page must not carry a QR image, a live code address or an open countdown
before the customer has picked an amount.
"""

import re


async def test_kiosk_screen_has_no_code_before_an_amount(client):
    page = await client.get("/kiosk/screen")
    assert page.status_code == 200
    assert 'data-phase="choose"' in page.text

    # no live code address anywhere in the page
    assert "/kiosk/qr/" not in page.text

    # the QR image exists but carries no source yet
    qr = re.search(r'<img id="qr"[^>]*>', page.text)
    assert qr is not None
    assert "src=" not in qr.group(0)

    # the whole code panel is closed
    panel = re.search(r'<div class="kiosk-code" id="code-panel"([^>]*)>', page.text)
    assert panel is not None
    assert "hidden" in panel.group(1)

    # and the choices live in their own panel, not over the code area
    assert 'id="choice-panel"' in page.text
