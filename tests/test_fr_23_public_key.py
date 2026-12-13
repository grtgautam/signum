"""FR-23: public keys are published; a private key is never returned."""

from conftest import enrol_kiosk, first_location, issue_code, make_org, signin


async def test_fr_23_pem_and_jwk_are_published(client):
    info = await make_org()
    await signin(client)
    kiosk_id, secret = await enrol_kiosk(client, await first_location(client))
    data = await issue_code(client, kiosk_id, secret)
    key_id = data["address"].split("/pay/", 1)[1].rsplit(".", 1)[0]
    from app.security import payload

    parsed = payload.parse(payload.b64d(key_id))

    pem = await client.get(f"/.well-known/signet/{info['org_id']}/{parsed.key_id}.pem")
    assert pem.status_code == 200
    assert pem.headers["content-type"].startswith("application/x-pem-file")
    assert pem.text.startswith("-----BEGIN PUBLIC KEY-----")

    jwks = await client.get(f"/.well-known/signet/{info['org_id']}.json")
    assert jwks.status_code == 200
    body = jwks.json()
    assert parsed.key_id in body
    assert body[parsed.key_id]["crv"] == "P-256"
    assert "d" not in body[parsed.key_id]  # a private JWK would carry d


async def test_fr_23_no_response_contains_a_private_key(client):
    await make_org()
    await signin(client)
    kiosk_id, secret = await enrol_kiosk(client, await first_location(client))
    data = await issue_code(client, kiosk_id, secret)

    for path in ("/", "/verify", "/app", "/app/locations", "/app/kiosks", "/app/users",
                 "/app/audit", "/app/settings"):
        response = await client.get(path)
        assert "PRIVATE KEY" not in response.text
