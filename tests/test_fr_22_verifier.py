"""FR-22: the verification page checks a code with no network call."""

from pathlib import Path

STATIC = Path(__file__).resolve().parents[1] / "app" / "static"


def test_fr_22_verify_js_makes_no_network_call():
    source = (STATIC / "verify.js").read_text()
    for forbidden in ("fetch(", "XMLHttpRequest", "WebSocket", "sendBeacon", "importScripts"):
        assert forbidden not in source, f"verify.js contains {forbidden}"


def test_fr_22_verify_js_uses_webcrypto():
    source = (STATIC / "verify.js").read_text()
    assert "crypto.subtle.verify" in source
    assert "ECDSA" in source
    assert "SHA-256" in source


def test_fr_22_verify_js_handles_malformed_hash_without_throwing():
    source = (STATIC / "verify.js").read_text()
    assert "try {\n      fromHash = decodeURIComponent" in source
    assert "catch (e)" in source


async def test_fr_22_verify_page_embeds_the_keys(client):
    from conftest import make_org

    await make_org()
    page = await client.get("/verify")
    assert page.status_code == 200
    assert 'id="keys"' in page.text
    assert '"kty": "EC"' in page.text
    assert "PRIVATE KEY" not in page.text
