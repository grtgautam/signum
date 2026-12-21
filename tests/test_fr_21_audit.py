"""FR-21: every administrative action writes one audit row."""

from sqlalchemy import select

from conftest import csrf, enrol_kiosk, first_location, make_org, signin


async def test_fr_21_actions_are_audited(client, db):
    from app.models import AuditLog

    await make_org()
    await signin(client)
    token = csrf((await client.get("/app/locations")).text)
    await client.post("/app/locations", data={"name": "Library, Vilnius", "csrf": token})

    location_id = await first_location(client)
    await enrol_kiosk(client, location_id)
    page = await client.get("/app/locations")
    await client.post(f"/app/locations/{location_id}/rename",
                      data={"name": "Parking, centre", "csrf": token})

    actions = [
        row.action
        for row in (await db.execute(select(AuditLog).order_by(AuditLog.created_at))).scalars()
    ]
    assert "org.created" in actions
    assert "signing_key.created" in actions
    assert "location.created" in actions
    assert "kiosk.enrolled" in actions
    assert "location.renamed" in actions

    page = await client.get("/app/audit")
    assert page.status_code == 200
    assert "Kiosk added" in page.text
    assert "kiosk.enrolled" not in page.text


async def test_fr_21_long_targets_are_truncated_not_500(client, db):
    from app.models import AuditLog

    await make_org()
    await signin(client)

    token = csrf((await client.get("/app/users")).text)
    invited = await client.post(
        "/app/users/invite",
        data={"email": "a" * 130 + "@example.test", "role": "owner", "csrf": token},
    )
    assert invited.status_code == 200, invited.text

    location_id = await first_location(client)
    kiosk_id, _secret = await enrol_kiosk(client, location_id, name="K" * 110)
    page = await client.get(f"/app/kiosks/{kiosk_id}")
    token = csrf(page.text)
    updated = await client.post(
        f"/app/kiosks/{kiosk_id}/settings",
        data={"csrf": token, "amount_mode": "customer", "max_amount": "10.00"},
    )
    assert updated.status_code == 303

    rows = (await db.execute(select(AuditLog))).scalars().all()
    assert rows
    assert all(len(row.target or "") <= 120 for row in rows)
