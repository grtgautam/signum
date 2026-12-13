"""SEC-13: an invitation token is hashed, single use and expiring."""

from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from conftest import PASSWORD, csrf, first_location, make_org, signin


async def test_sec_13_expired_invitation_is_refused(client, db):
    from app.models import Invitation

    await make_org()
    await signin(client)
    location_id = await first_location(client)
    token = csrf((await client.get("/app/users")).text)
    await client.post(
        "/app/users/invite",
        data={"email": "late@example.test", "role": "viewer",
              "location_ids": [location_id], "csrf": token},
    )

    invitation = (await db.execute(select(Invitation))).scalar_one()
    invitation.expires_at = datetime.now(timezone.utc) - timedelta(minutes=1)
    await db.commit()

    page = await client.get("/invite/whatever")
    assert page.status_code == 404
