"""FR-03: the signature is 64 bytes, verifies with the published key, and the QR stays small."""

import segno

from app.security import keys, payload
from conftest import enrol_kiosk, first_location, issue_code, make_org, signin


async def test_fr_03_signature_verifies_with_the_published_key(client):
    await make_org()
    await signin(client)
    kiosk_id, secret = await enrol_kiosk(client, await first_location(client))
    data = await issue_code(client, kiosk_id, secret)

    token = data["address"].split("/pay/", 1)[1]
    payload_b64, signature_b64 = token.rsplit(".", 1)
    raw = payload.b64d(payload_b64)
    signature = payload.b64d(signature_b64)
    assert len(signature) == 64

    parsed = payload.parse(raw)
    pem = await client.get(f"/pub/{parsed.org_id}/{parsed.key_id}.pem")
    assert pem.status_code == 200
    public_der = keys.serialization.load_pem_public_key(pem.text.encode()).public_bytes(
        keys.Encoding.DER, keys.PublicFormat.SubjectPublicKeyInfo
    )
    assert keys.verify(public_der, raw, signature)


async def test_fr_03_qr_version_and_address_length(client):
    await make_org()
    await signin(client)
    kiosk_id, secret = await enrol_kiosk(client, await first_location(client))
    data = await issue_code(client, kiosk_id, secret, amount_minor=99_999_999)

    assert len(data["address"].encode()) <= 415
    qr = segno.make(data["address"], error="m")
    assert qr.version <= 15
