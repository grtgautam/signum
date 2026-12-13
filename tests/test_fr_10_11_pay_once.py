"""FR-10 and FR-11: one payment, one transaction row, a second confirmation is neutral."""

from sqlalchemy import func, select

from conftest import enrol_kiosk, first_location, issue_code, make_org, signin


async def test_fr_10_11_one_payment_one_transaction(client, db):
    from app.models import Transaction

    await make_org()
    await signin(client)
    kiosk_id, secret = await enrol_kiosk(client, await first_location(client))
    data = await issue_code(client, kiosk_id, secret)

    await client.get(data["address"], follow_redirects=False)
    form = await client.get("/pay/session")
    assert form.status_code == 200
    assert "Pay 5.00 EUR" in form.text

    paid = await client.post("/pay/session/pay", follow_redirects=False)
    assert paid.status_code == 303
    result = await client.get(paid.headers["location"])
    assert result.status_code == 200
    assert "Payment complete" in result.text

    again = await client.post("/pay/session/pay", follow_redirects=False)
    assert again.status_code == 200
    assert "already been handled" in again.text

    count = (
        await db.execute(
            select(func.count()).select_from(Transaction).where(
                Transaction.payment_request_id == data["request_id"]
            )
        )
    ).scalar_one()
    assert count == 1


async def test_fr_10_result_needs_the_token(client):
    await make_org()
    await signin(client)
    kiosk_id, secret = await enrol_kiosk(client, await first_location(client))
    data = await issue_code(client, kiosk_id, secret)
    await client.get(data["address"], follow_redirects=False)
    await client.post("/pay/session/pay", follow_redirects=False)

    response = await client.get(f"/pay/result/{data['request_id']}")
    assert response.status_code == 404
