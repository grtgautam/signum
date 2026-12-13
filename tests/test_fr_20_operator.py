"""FR-20: the operator suspends an organisation; its kiosks stop, its dashboard stays readable."""

from conftest import (
    PASSWORD, csrf, enrol_kiosk, first_location, issue_code, make_org, signin, signout,
)


async def _operator(db):
    from app.ids import new_id
    from app.models import User
    from app.security import passwords

    user = User(id=new_id(), email="operator@example.test",
                password_hash=passwords.hash_password(PASSWORD), is_operator=True)
    db.add(user)
    await db.commit()
    return user


async def test_fr_20_suspend_blocks_codes_and_keeps_the_dashboard(client, db):
    info = await make_org()
    await signin(client)
    kiosk_id, secret = await enrol_kiosk(client, await first_location(client))
    await issue_code(client, kiosk_id, secret)

    await _operator(db)
    operator = client
    assert (await signout(operator)).status_code == 303
    await signin(operator, "operator@example.test", PASSWORD)

    listing = await operator.get("/ops")
    assert listing.status_code == 200
    assert "Evertas, UAB" in listing.text

    token = csrf(listing.text)
    suspended = await operator.post(
        f"/ops/organisations/{info['org_id']}/suspend", data={"csrf": token}
    )
    assert suspended.status_code == 303

    blocked = await client.post(
        "/kiosk/api/codes", json={"amount_minor": 500, "currency": "EUR"},
        headers={"Authorization": f"Kiosk {kiosk_id}:{secret}"},
    )
    assert blocked.status_code == 409
    assert "suspended" in blocked.json()["error"]

    await signout(operator)
    await signin(client)
    dashboard = await client.get("/app")
    assert dashboard.status_code == 200
    assert "Evertas, UAB" in dashboard.text


async def test_fr_20_operator_cannot_edit_tenant_records(client, db):
    await make_org()
    await _operator(db)
    await signin(client, "operator@example.test", PASSWORD)
    assert (await client.get("/app")).status_code == 404
