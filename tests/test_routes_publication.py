"""Key publication at the well-known address, and the old path kept alive."""

from conftest import enrol_kiosk, first_location, issue_code, make_org, signin


async def _key_id(client, data):
    from app.security import payload

    token = data["address"].split("/pay/", 1)[1].rsplit(".", 1)[0]
    return payload.parse(payload.b64d(token)).key_id


async def test_well_known_json_and_pem_are_public_and_cacheable(client):
    info = await make_org()
    await signin(client)
    kiosk_id, secret = await enrol_kiosk(client, await first_location(client))
    data = await issue_code(client, kiosk_id, secret)
    key_id = await _key_id(client, data)

    json_key = await client.get(f"/.well-known/signum/{info['org_id']}.json")
    assert json_key.status_code == 200
    assert json_key.headers["cache-control"] == "public, max-age=3600"
    assert key_id in json_key.json()
    assert json_key.json()[key_id]["crv"] == "P-256"
    assert "d" not in json_key.json()[key_id]

    pem = await client.get(f"/.well-known/signum/{info['org_id']}/{key_id}.pem")
    assert pem.status_code == 200
    assert pem.headers["cache-control"] == "public, max-age=3600"
    assert pem.text.startswith("-----BEGIN PUBLIC KEY-----")

    active_pem = await client.get(f"/.well-known/signum/{info['org_id']}.pem")
    assert active_pem.status_code == 200
    assert "PRIVATE KEY" not in active_pem.text

    legacy_json = await client.get(f"/.well-known/signet/{info['org_id']}.json")
    assert legacy_json.status_code == 200


async def test_old_publication_path_still_works(client):
    info = await make_org()
    await signin(client)
    kiosk_id, secret = await enrol_kiosk(client, await first_location(client))
    data = await issue_code(client, kiosk_id, secret)
    key_id = await _key_id(client, data)

    old = await client.get(f"/pub/{info['org_id']}/{key_id}.pem")
    assert old.status_code == 200
    assert "PRIVATE KEY" not in old.text
