"""The operator console is separate and cannot read tenant records."""

from conftest import PASSWORD, make_org, signin_attempt


async def _make_operator(email="owner@example.test"):
    from sqlalchemy import select

    from app.db import SessionLocal
    from app.models import User

    async with SessionLocal() as session:
        user = (
            await session.execute(select(User).where(User.email == email))
        ).scalar_one()
        user.is_operator = True
        await session.commit()


async def test_operator_console_needs_an_operator(client):
    await make_org()
    from conftest import signin

    await signin(client)
    response = await client.get("/ops")
    assert response.status_code == 403


async def test_operator_sees_a_name_and_a_status_not_a_payment(client):
    await make_org(email="ops@example.test", org_name="Evertas, UAB")
    await _make_operator("ops@example.test")

    response = await signin_attempt(
        client, "ops@example.test", PASSWORD, follow_redirects=True
    )
    assert response.status_code == 200
    assert str(response.url).endswith("/ops")
    page = response.text
    assert "Evertas, UAB" in page
    assert "Platform health" in page
    assert "Payments today" not in page
    assert "Kiosks" in page


async def test_ops_signin_page_exists_and_legacy_path_redirects(client):
    page = await client.get("/ops/signin")
    assert page.status_code == 200
    assert "Operator sign in" in page.text

    legacy = await client.get("/operator", follow_redirects=False)
    assert legacy.status_code == 308
    assert legacy.headers["location"] == "/ops"
