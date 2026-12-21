import pytest
from sqlalchemy import select
from tests.conftest import make_org, signin, csrf
from app.db import SessionLocal
from app.models import Organisation, User
from app.services import ops_metrics, orgs
from app.settings import get_settings

@pytest.mark.asyncio
async def test_reserved_demo_name_rejected(db):
    with pytest.raises(orgs.RegistrationError):
        await orgs.register(db, org_name="VoltGrid Charging", email="x@example.test", password="correct horse battery staple", location_name="L", settings=get_settings())

@pytest.mark.asyncio
async def test_demo_sandbox_blocks_export_and_password(client):
    org = await make_org(org_name="Demo Sandbox Co")
    async with SessionLocal() as s:
        o = await s.get(Organisation, org["org_id"]); o.is_demo = True
        u = await s.get(User, org["user_id"]); u.is_demo = True
        await s.commit()
    await signin(client, org["email"])
    r = await client.get("/app/transactions/export")
    assert r.status_code == 405  # CSV export is POST-only
    page = await client.get("/app/transactions")
    r = await client.post("/app/transactions/export", data={"csrf": csrf(page.text)})
    assert r.status_code == 403  # and the demo sandbox refuses the POST
    page = await client.get("/app/me/password")
    r = await client.post("/app/me/password", data={"current": org["password"], "new": "another correct horse staple", "again": "another correct horse staple", "csrf": csrf(page.text)})
    assert r.status_code == 403
    assert "demo sandbox" in r.text.lower()

@pytest.mark.asyncio
async def test_ops_excludes_demo_from_totals(db):
    org = await make_org(org_name="Demo Ops Co")
    async with SessionLocal() as s:
        o = await s.get(Organisation, org["org_id"]); o.is_demo = True; await s.commit()
    report = await ops_metrics.collect(db)
    assert report.rows[0].is_demo is True
    assert report.totals.organisations == 0

@pytest.mark.asyncio
async def test_false_words_overview(client):
    org = await make_org(org_name="Words Co")
    await signin(client, org["email"])
    page = await client.get("/app")
    assert "Payment success rate" not in page.text
    assert "Payments today" in page.text
