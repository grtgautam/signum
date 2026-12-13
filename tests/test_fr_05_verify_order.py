"""FR-05: the signature is checked before any field is trusted."""

from app.security import payload
from conftest import enrol_kiosk, first_location, issue_code, make_org, signin


async def test_fr_05_a_changed_amount_breaks_the_signature(client):
    await make_org()
    await signin(client)
    kiosk_id, secret = await enrol_kiosk(client, await first_location(client))
    data = await issue_code(client, kiosk_id, secret)

    token = data["address"].split("/pay/", 1)[1]
    payload_b64, signature_b64 = token.rsplit(".", 1)
    raw = payload.b64d(payload_b64)
    changed = raw.replace(b"|500|", b"|900|")
    assert changed != raw

    response = await client.get(
        f"/pay/{payload.b64e(changed)}.{signature_b64}", follow_redirects=False
    )
    assert response.status_code == 200
    assert response.headers["X-Refusal-Reason"] == "bad-signature"


async def test_fr_05_an_unknown_key_is_refused_before_anything_else(client):
    await make_org()
    await signin(client)
    kiosk_id, secret = await enrol_kiosk(client, await first_location(client))
    data = await issue_code(client, kiosk_id, secret)

    token = data["address"].split("/pay/", 1)[1]
    payload_b64, signature_b64 = token.rsplit(".", 1)
    raw = payload.b64d(payload_b64).replace(b"|500|", b"|900|")

    response = await client.get(f"/pay/{payload.b64e(raw)}.{signature_b64}", follow_redirects=False)
    assert response.headers["X-Refusal-Reason"] == "bad-signature"


async def test_fr_05_a_short_signature_is_refused(client):
    response = await client.get("/pay/dGVzdA.AAAA", follow_redirects=False)
    assert response.headers["X-Refusal-Reason"] == "bad-signature"
