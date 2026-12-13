"""FR-08: a disabled kiosk, a suspended organisation and a changed field are refused."""

from sqlalchemy import select

from app.security import keys, payload
from app.settings import get_settings
from conftest import csrf, enrol_kiosk, first_location, issue_code, make_org, signin


async def test_fr_08_disabled_kiosk_refuses_its_codes(client):
    await make_org()
    await signin(client)
    kiosk_id, secret = await enrol_kiosk(client, await first_location(client))
    data = await issue_code(client, kiosk_id, secret)

    page = await client.get(f"/app/kiosks/{kiosk_id}")
    response = await client.post(
        f"/app/kiosks/{kiosk_id}/disable", data={"csrf": csrf(page.text)}
    )
    assert response.status_code == 303

    scan = await client.get(data["address"], follow_redirects=False)
    assert scan.headers["X-Refusal-Reason"] == "inactive"


async def test_fr_08_suspended_organisation_refuses_its_codes(client, db):
    from app.models import Organisation

    info = await make_org()
    await signin(client)
    kiosk_id, secret = await enrol_kiosk(client, await first_location(client))
    data = await issue_code(client, kiosk_id, secret)

    org = await db.get(Organisation, info["org_id"])
    org.status = "suspended"
    await db.commit()

    scan = await client.get(data["address"], follow_redirects=False)
    assert scan.headers["X-Refusal-Reason"] == "inactive"


async def test_fr_08_a_validly_signed_but_different_row_is_changed(client, db):
    """A signature over a payload that does not match the stored row is 'changed'."""
    from app.models import PaymentRequest, SigningKey

    info = await make_org()
    await signin(client)
    kiosk_id, secret = await enrol_kiosk(client, await first_location(client))
    data = await issue_code(client, kiosk_id, secret)

    row = (
        await db.execute(select(PaymentRequest).where(PaymentRequest.id == data["request_id"]))
    ).scalar_one()
    key = await db.get(SigningKey, row.key_id)
    private_der = keys.decrypt(key.private_key_enc, get_settings().kek)

    forged = payload.build(
        org_id=row.organisation_id, kiosk_id=row.kiosk_id, amount_minor=row.amount_minor + 100,
        currency=row.currency, iat=int(row.issued_at.timestamp()),
        exp=int(row.expires_at.timestamp()), nonce=row.nonce, key_id=row.key_id,
    )
    signature = keys.sign(private_der, forged.encode())
    response = await client.get(
        f"/pay/{payload.b64e(forged.encode())}.{payload.b64e(signature)}", follow_redirects=False
    )
    assert response.headers["X-Refusal-Reason"] == "changed"
