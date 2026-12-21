"""FR-16: an invitation is single use, hashed, and carries a role and a location scope."""

import re

from sqlalchemy import select

from conftest import PASSWORD, accept_invite, csrf, first_location, make_org, signin


async def test_fr_16_invitation_flow(client, db):
    from app.models import Invitation, Membership, MembershipLocation

    await make_org()
    await signin(client)
    location_id = await first_location(client)
    page = await client.get("/app/users")
    token = csrf(page.text)

    invited = await client.post(
        "/app/users/invite",
        data={"email": "manager@example.test", "role": "manager",
              "location_ids": [location_id], "csrf": token},
    )
    assert invited.status_code == 200
    link = re.search(r"/invite/([A-Za-z0-9_-]+)", invited.text).group(1)

    invitation = (await db.execute(select(Invitation))).scalar_one()
    assert invitation.token_hash != link.encode()
    assert len(invitation.token_hash) == 32

    other = client
    form = await other.get(f"/invite/{link}")
    assert form.status_code == 200
    assert "Evertas, UAB" in form.text
    assert invitation.organisation_id not in form.text
    accepted = await accept_invite(other, link)
    assert accepted.status_code == 303

    membership = (await db.execute(select(Membership).where(Membership.role == "manager"))).scalar_one()
    scopes = (
        await db.execute(
            select(MembershipLocation).where(MembershipLocation.membership_id == membership.id)
        )
    ).scalars().all()
    assert [s.location_id for s in scopes] == [location_id]

    again = await other.get(f"/invite/{link}")
    assert again.status_code == 404


async def test_fr_16_duplicate_location_in_invite_is_one_link(client, db):
    from app.models import InvitationLocation

    await make_org()
    await signin(client)
    location_id = await first_location(client)
    token = csrf((await client.get("/app/users")).text)

    response = await client.post(
        "/app/users/invite",
        data={"email": "duplicate@example.test", "role": "viewer",
              "location_ids": [location_id, location_id], "csrf": token},
    )
    assert response.status_code == 200, response.text
    links = (await db.execute(select(InvitationLocation))).scalars().all()
    assert [link.location_id for link in links] == [location_id]


async def test_fr_16_manager_needs_a_location(client):
    await make_org()
    await signin(client)
    token = csrf((await client.get("/app/users")).text)
    response = await client.post(
        "/app/users/invite",
        data={"email": "noscope@example.test", "role": "manager", "csrf": token},
    )
    assert response.status_code == 400
    assert "at least one location" in response.text
