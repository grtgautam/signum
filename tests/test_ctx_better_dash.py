"""Dashboard context improvements: true totals, private exact search,
duplicate warning, filters, matching CSV and the detail timeline."""

import csv
import io
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import select

from conftest import PASSWORD, csrf, make_org, signin

from app.db import SessionLocal
from app.ids import new_id
from app.models import (
    AuditLog, Kiosk, Location, Membership, MembershipLocation, Organisation,
    PaymentRequest, Transaction, User,
)
from app.security import passwords

AUTO = object()
VILNIUS = ZoneInfo("Europe/Vilnius")


def local_day(offset=0, hour=9, minute=0, second=0):
    """A Vilnius wall-clock time on a day offset from today, as UTC."""
    day = datetime.now(VILNIUS).date() + timedelta(days=offset)
    return datetime.combine(
        day, time(hour, minute, second), tzinfo=VILNIUS
    ).astimezone(timezone.utc)


def clock(value):
    return value.astimezone(VILNIUS).strftime("%H:%M:%S")


def local_time(value):
    return value.astimezone(VILNIUS).strftime("%d %b %Y, %H:%M")


async def org_setup(email="owner@example.test", org_name="Evertas, UAB",
                    location_name="Parking, Kaunas"):
    info = await make_org(email=email, org_name=org_name,
                          location_name=location_name)
    async with SessionLocal() as session:
        org = await session.get(Organisation, info["org_id"])
        location = (
            await session.execute(
                select(Location).where(
                    Location.organisation_id == info["org_id"]
                )
            )
        ).scalars().first()
        return info, org.signing_key_id, location.id


async def add_location(org_id, name):
    async with SessionLocal() as session:
        row = Location(id=new_id(), organisation_id=org_id, name=name)
        session.add(row)
        await session.commit()
        return row.id


async def add_kiosk(org_id, location_id, name):
    async with SessionLocal() as session:
        row = Kiosk(
            id=new_id(), location_id=location_id, organisation_id=org_id,
            name=name, secret_hash=b"x" * 32, status="active",
            context_type="parking_plate", context_label="Vehicle plate",
        )
        session.add(row)
        await session.commit()
        return row.id


def payment_rows(org_id, key_id, kiosk_id, *, amount=500, currency="EUR",
                 status="approved", at=None, context_value="ABC123",
                 ref=None, gateway=None, scanned_at=AUTO,
                 request_status=None):
    at = at or datetime.now(timezone.utc)
    issued = at - timedelta(minutes=3)
    if scanned_at is AUTO:
        scanned_at = at - timedelta(minutes=1) if status else None
    if request_status is None:
        request_status = (
            "paid" if status == "approved"
            else "declined" if status == "declined" else "issued"
        )
    request_row = PaymentRequest(
        id=new_id(), organisation_id=org_id, kiosk_id=kiosk_id,
        ref=ref or new_id(), amount_minor=amount, currency=currency,
        nonce=new_id() + new_id(), key_id=key_id, issued_at=issued,
        expires_at=issued + timedelta(seconds=90), status=request_status,
        scanned_at=scanned_at,
        context_type="parking_plate" if context_value else None,
        context_label="Vehicle plate" if context_value else None,
        context_value=context_value,
    )
    transaction = None
    if status:
        transaction = Transaction(
            id=new_id(), payment_request_id=request_row.id,
            reference=gateway or new_id(), status=status,
            amount_minor=amount, created_at=at,
        )
    return request_row, transaction


async def seed(org_id, key_id, kiosk_id, **kwargs):
    request_row, transaction = payment_rows(org_id, key_id, kiosk_id, **kwargs)
    async with SessionLocal() as session:
        session.add(request_row)
        if transaction is not None:
            session.add(transaction)
        await session.commit()
    return request_row.id


async def seed_many(org_id, key_id, kiosk_id, specs):
    async with SessionLocal() as session:
        for spec in specs:
            request_row, transaction = payment_rows(
                org_id, key_id, kiosk_id, **spec
            )
            session.add(request_row)
            if transaction is not None:
                session.add(transaction)
        await session.commit()


async def search(client, q="", **fields):
    page = await client.get("/app/transactions")
    data = {"q": q, "status": "", "location": "", "kiosk": "",
            "period": "all", "csrf": csrf(page.text)}
    data.update(fields)
    return await client.post("/app/transactions", data=data)


async def export_post(client, **fields):
    page = await client.get("/app/transactions")
    today = datetime.now(VILNIUS).date()
    data = {
        "start": (today - timedelta(days=30)).isoformat(),
        "end": today.isoformat(), "location": "", "status": "",
        "kiosk": "", "period": "all", "q": "", "csrf": csrf(page.text),
    }
    data.update(fields)
    return await client.post("/app/transactions/export", data=data)


def csv_rows(response):
    return list(csv.reader(io.StringIO(response.text)))


def test_site_time_filter_is_vilnius_and_log_pages_label_the_zone():
    from pathlib import Path

    from app.templating import clock as fmt_clock, local_datetime, local_time as fmt_time

    winter = datetime(2026, 12, 29, 23, 49, tzinfo=timezone.utc)
    assert fmt_time(winter) == "30 Dec 2026, 01:49"
    assert local_datetime(winter) == "30 Dec 2026, 01:49:00"
    assert fmt_clock(winter) == "01:49:00"
    summer = datetime(2026, 6, 30, 23, 0, tzinfo=timezone.utc)
    assert fmt_time(summer) == "01 Jul 2026, 02:00"  # EEST is UTC+3
    root = Path(__file__).resolve().parent.parent / "app" / "templates"
    for name in (
        "dash/events.html", "dash/audit.html", "dash/transactions.html",
        "dash/transaction.html", "dash/layout.html", "operator/list.html",
    ):
        assert "Vilnius time (Europe/Vilnius)" in (
            root / name
        ).read_text(encoding="utf-8"), name


async def test_log_times_render_in_vilnius_time(client):
    from app.services import events

    info, _key_id, _location_id = await org_setup()
    logged_at = datetime.now(timezone.utc) - timedelta(minutes=1)
    async with SessionLocal() as session:
        await events.log(
            session, type=events.BAD_SIGNATURE, organisation_id=info["org_id"],
            secret="test-session-secret-that-is-long-enough-32", now=logged_at,
        )
        await session.commit()
    async with SessionLocal() as session:
        audit = (
            await session.execute(
                select(AuditLog).where(AuditLog.organisation_id == info["org_id"])
                .order_by(AuditLog.created_at.desc()).limit(1)
            )
        ).scalar_one()
        audit_at = audit.created_at
    await signin(client, info["email"])

    page = await client.get("/app/security-events")
    assert "Times are shown in Vilnius time (Europe/Vilnius)." in page.text
    assert local_time(logged_at) in page.text

    audit_page = await client.get("/app/audit")
    assert "Times are shown in Vilnius time (Europe/Vilnius)." in audit_page.text
    assert local_time(audit_at) in audit_page.text


# ------------------------------------------------------------------ totals
async def test_totals_cover_full_filtered_set_beyond_200_per_currency(client):
    info, key_id, location_id = await org_setup()
    kiosk_id = await add_kiosk(info["org_id"], location_id, "Parking")
    now = datetime.now(timezone.utc)
    specs = [
        {"amount": 100, "currency": "EUR", "at": now - timedelta(minutes=i)}
        for i in range(205)
    ]
    specs += [
        {"amount": 200, "currency": "USD", "at": now - timedelta(minutes=i)}
        for i in range(3)
    ]
    specs += [
        {"amount": 999, "currency": "EUR", "status": "declined",
         "at": now - timedelta(minutes=i)}
        for i in range(2)
    ]
    await seed_many(info["org_id"], key_id, kiosk_id, specs)
    await signin(client, info["email"])

    page = await client.get("/app/transactions")
    assert page.status_code == 200
    assert "Showing newest 200 of 210" in page.text
    assert page.text.count("data-drawer>") == 200
    assert "208 approved" in page.text
    assert "2 declined" in page.text
    # Per currency over all 210, never one mixed sum, never only the page.
    assert "205.00 EUR approved total" in page.text
    assert "6.00 USD approved total" in page.text
    assert "211.00" not in page.text

    # The same true totals under a search that matches the whole set.
    result = await search(client, "abc 123")
    assert "Showing newest 200 of 210" in result.text
    assert "205.00 EUR approved total" in result.text

    # And under a status filter the approved total is honestly empty.
    declined = await search(client, "", status="declined")
    assert "Showing newest 2 of 2" in declined.text
    assert "0 approved" in declined.text
    assert "no approved payments in this view" in declined.text
    assert "205.00 EUR" not in declined.text


# ------------------------------------------------------------------ search
async def test_search_matches_both_references_exactly_and_post_only(client):
    info, key_id, location_id = await org_setup()
    kiosk_id = await add_kiosk(info["org_id"], location_id, "Parking")
    await seed(info["org_id"], key_id, kiosk_id, context_value="ABC123",
               ref="PAYREF01", gateway="GW01-AAAA")
    await seed(info["org_id"], key_id, kiosk_id, context_value="XYZ789",
               ref="PAYREF02", gateway="GW02-BBBB")
    await signin(client, info["email"])

    # The payment reference and the gateway reference on the receipt both
    # find the payment, case-insensitively and exactly.
    by_payment_ref = await search(client, "payref01")
    assert "GW01-AAAA" in by_payment_ref.text
    assert "GW02-BBBB" not in by_payment_ref.text
    by_gateway_ref = await search(client, "gw02-bbbb")
    assert "GW02-BBBB" in by_gateway_ref.text
    assert "GW01-AAAA" not in by_gateway_ref.text
    by_plate = await search(client, "abc 123")
    assert "GW01-AAAA" in by_plate.text
    assert "GW02-BBBB" not in by_plate.text

    for partial in ("ABC", "ABC12", "GW01", "PAYREF", "%", "ABC_123"):
        result = await search(client, partial)
        assert "No transactions in this view" in result.text, partial
        assert "GW01-AAAA" not in result.text, partial

    # A q in the address is ignored: the plate never travels in the URL,
    # the search box stays empty and nothing is filtered by it.
    for query in ("ABC123", "ZZZ999"):
        page = await client.get(f"/app/transactions?q={query}")
        assert page.status_code == 200
        assert "Showing newest 2 of 2" in page.text, query
        assert "GW01-AAAA" in page.text and "GW02-BBBB" in page.text
        assert 'name="q" value=""' in page.text, query


# ------------------------------------------------------------------ filters
async def test_filters_period_kiosk_status_location_and_active_line(client):
    info, key_id, location_id = await org_setup()
    other_location = await add_location(info["org_id"], "Cafe, Kaunas")
    kiosk_one = await add_kiosk(info["org_id"], location_id, "Gate one")
    kiosk_two = await add_kiosk(info["org_id"], location_id, "Gate two")
    kiosk_three = await add_kiosk(info["org_id"], other_location, "Cafe till")
    org_id = info["org_id"]
    await seed(org_id, key_id, kiosk_one, at=local_day(0, 9),
               gateway="TODAY-K1-OK", context_value="AAA111")
    await seed(org_id, key_id, kiosk_two, at=local_day(0, 10),
               status="declined", gateway="TODAY-K2-NO",
               context_value="BBB222")
    await seed(org_id, key_id, kiosk_three, at=local_day(0, 11),
               gateway="TODAY-K3-OK", context_value="CCC333")
    await seed(org_id, key_id, kiosk_one, at=local_day(-1, 9),
               gateway="YDAY-K1-OK", context_value="AAA111")
    await seed(org_id, key_id, kiosk_one, at=local_day(-6, 9),
               gateway="SIXD-K1-OK", context_value="AAA111")
    await seed(org_id, key_id, kiosk_one, at=local_day(-7, 9),
               gateway="SEVD-K1-OK", context_value="AAA111")
    await signin(client, info["email"])

    today = await search(client, "", period="today")
    assert "Showing newest 3 of 3" in today.text
    assert "TODAY-K1-OK" in today.text and "YDAY-K1-OK" not in today.text
    assert "Filters: Today" in today.text
    assert "Clear filters" in today.text

    yesterday = await search(client, "", period="yesterday")
    assert "Showing newest 1 of 1" in yesterday.text
    assert "YDAY-K1-OK" in yesterday.text
    assert "Filters: Yesterday" in yesterday.text

    week = await search(client, "", period="7d")
    assert "Showing newest 5 of 5" in week.text
    assert "SIXD-K1-OK" in week.text and "SEVD-K1-OK" not in week.text
    assert "Filters: Last 7 days" in week.text

    # Period, kiosk and status combine, and the totals follow them.
    combined = await search(client, "", period="today", kiosk=kiosk_one,
                            status="approved")
    assert "Showing newest 1 of 1" in combined.text
    assert "TODAY-K1-OK" in combined.text
    assert "TODAY-K3-OK" not in combined.text
    assert "Filters: Today · Approved · Gate one" in combined.text

    by_location = await search(client, "", location=other_location)
    assert "Showing newest 1 of 1" in by_location.text
    assert "TODAY-K3-OK" in by_location.text
    assert "TODAY-K1-OK" not in by_location.text

    # Non-sensitive filters may also arrive by GET; unknown values fall
    # back to all time / all kiosks instead of erroring or leaking.
    page = await client.get("/app/transactions?period=yesterday")
    assert "Showing newest 1 of 1" in page.text
    page = await client.get("/app/transactions?period=banana&kiosk=nope")
    assert "Showing newest 6 of 6" in page.text


# ---------------------------------------------------------------- duplicates
async def test_duplicate_warning_same_context_amount_today_with_times(client):
    info, key_id, location_id = await org_setup()
    kiosk_one = await add_kiosk(info["org_id"], location_id, "Gate one")
    kiosk_two = await add_kiosk(info["org_id"], location_id, "Gate two")
    org_id = info["org_id"]
    first_at, second_at = local_day(0, 9, 0), local_day(0, 9, 5)
    await seed(org_id, key_id, kiosk_one, at=first_at, amount=500,
               gateway="DUP-FIRST")
    await seed(org_id, key_id, kiosk_one, at=second_at, amount=500,
               gateway="DUP-SECOND")
    # Same plate today at another amount, yesterday at the same amount and
    # a declined answer today must not join the warning.
    await seed(org_id, key_id, kiosk_one, at=local_day(0, 10), amount=250,
               gateway="OTHER-AMOUNT")
    await seed(org_id, key_id, kiosk_one, at=local_day(-1, 9), amount=500,
               gateway="YESTERDAY-ONE")
    await seed(org_id, key_id, kiosk_one, at=local_day(0, 11), amount=500,
               status="declined", gateway="DECLINED-ONE")
    await seed(org_id, key_id, kiosk_two, at=local_day(0, 12), amount=500,
               context_value="DEF456", gateway="OTHER-PLATE")
    await signin(client, info["email"])

    page = await client.get("/app/transactions")
    assert (
        "Possible duplicate today at Parking, Kaunas: 2 approved payments for "
        "Vehicle plate: ABC 123 at 5.00 EUR each "
        f"({clock(first_at)}, {clock(second_at)})"
    ) in page.text

    # Searching one payment by its gateway reference still warns about
    # the other payment for the same plate.
    by_ref = await search(client, "dup-first")
    assert "Possible duplicate today at " in by_ref.text

    # Another plate, and a kiosk filter that excludes the duplicates,
    # do not warn.
    other = await search(client, "def 456")
    assert "Possible duplicate" not in other.text
    filtered = await search(client, "", kiosk=kiosk_two)
    assert "Possible duplicate" not in filtered.text


async def test_no_duplicate_warning_for_other_amounts_or_yesterday(client):
    info, key_id, location_id = await org_setup()
    kiosk_id = await add_kiosk(info["org_id"], location_id, "Gate one")
    org_id = info["org_id"]
    # Same plate today, different amounts: two real payments, no warning.
    await seed(org_id, key_id, kiosk_id, at=local_day(0, 9), amount=500)
    await seed(org_id, key_id, kiosk_id, at=local_day(0, 10), amount=250)
    # Same plate and amount, but yesterday.
    await seed(org_id, key_id, kiosk_id, at=local_day(-1, 9), amount=700)
    await seed(org_id, key_id, kiosk_id, at=local_day(-1, 10), amount=700)
    # Same plate and amount today, but declined.
    await seed(org_id, key_id, kiosk_id, at=local_day(0, 11), amount=900,
               status="declined")
    await seed(org_id, key_id, kiosk_id, at=local_day(0, 12), amount=900,
               status="declined")
    await signin(client, info["email"])

    page = await client.get("/app/transactions")
    assert "Possible duplicate" not in page.text
    result = await search(client, "abc 123")
    assert "Possible duplicate" not in result.text


# -------------------------------------------------------------------- detail
async def test_detail_timeline_copy_refs_and_other_payments(client):
    info, key_id, location_id = await org_setup()
    kiosk_id = await add_kiosk(info["org_id"], location_id, "Gate one")
    org_id = info["org_id"]
    answered_at = local_day(0, 10, 3)
    main_id = await seed(
        org_id, key_id, kiosk_id, at=answered_at, amount=500,
        ref="PAYREF01", gateway="GW01-AAAA",
        scanned_at=local_day(0, 10, 2),
    )
    # Eleven other payments for the same plate, one for another plate.
    for index in range(11):
        await seed(org_id, key_id, kiosk_id,
                   at=local_day(0, 8) + timedelta(minutes=index),
                   gateway=f"OTHER-{index:02d}")
    await seed(org_id, key_id, kiosk_id, at=local_day(0, 8),
               context_value="XYZ789", gateway="OTHER-PLATE")
    await signin(client, info["email"])

    page = await client.get(f"/app/transactions/{main_id}")
    assert page.status_code == 200
    issued = page.text.index("Code issued")
    scanned = page.text.index("Scanned on the customer")
    approved = page.text.index("Approved<")
    assert issued < scanned < approved
    assert local_time(answered_at - timedelta(minutes=3)) in page.text
    assert local_time(local_day(0, 10, 2)) in page.text
    assert local_time(answered_at) in page.text
    assert 'data-copy="PAYREF01"' in page.text
    assert "Copy payment reference" in page.text
    assert 'data-copy="GW01-AAAA"' in page.text
    assert "Copy gateway reference" in page.text
    assert "Other payments for Vehicle plate: ABC 123" in page.text
    assert "Showing newest 10 of 11" in page.text
    assert "OTHER-10" in page.text and "OTHER-00" not in page.text
    assert "OTHER-PLATE" not in page.text


async def test_detail_declined_and_expired_timelines(client):
    info, key_id, location_id = await org_setup()
    kiosk_id = await add_kiosk(info["org_id"], location_id, "Gate one")
    org_id = info["org_id"]
    declined_id = await seed(
        org_id, key_id, kiosk_id, at=local_day(0, 10), status="declined",
        gateway="GW-DECLINED", scanned_at=None,
    )
    expired_id = await seed(
        org_id, key_id, kiosk_id, at=local_day(0, 11), status=None,
        request_status="expired", context_value=None, ref="PAYEXPIRED",
    )
    await signin(client, info["email"])

    page = await client.get(f"/app/transactions/{declined_id}")
    assert "Declined" in page.text
    assert "No scan recorded." in page.text
    assert 'data-copy="GW-DECLINED"' in page.text

    page = await client.get(f"/app/transactions/{expired_id}")
    assert "Expired" in page.text
    assert "No payment was taken." in page.text
    assert 'data-copy="PAYEXPIRED"' in page.text
    assert "Copy gateway reference" not in page.text
    assert "Other payments for" not in page.text


# --------------------------------------------------------------- CSV export
async def test_csv_matches_filters_both_refs_and_audit_never_plate(client):
    info, key_id, location_id = await org_setup()
    kiosk_one = await add_kiosk(info["org_id"], location_id, "Gate one")
    kiosk_two = await add_kiosk(info["org_id"], location_id, "Gate two")
    org_id = info["org_id"]
    await seed(org_id, key_id, kiosk_one, at=local_day(0, 9),
               ref="PAYREF01", gateway="GW01-AAAA")
    await seed(org_id, key_id, kiosk_one, at=local_day(0, 10),
               status="declined", ref="PAYREF02", gateway="GW02-BBBB")
    await seed(org_id, key_id, kiosk_two, at=local_day(0, 11),
               ref="PAYREF03", gateway="GW03-CCCC")
    await seed(org_id, key_id, kiosk_one, at=local_day(-1, 9),
               ref="PAYREF04", gateway="GW04-DDDD")
    await seed(org_id, key_id, kiosk_one, at=local_day(0, 12),
               context_value="XYZ789", ref="PAYREF05", gateway="GW05-EEEE")
    await signin(client, info["email"])

    # The posted export matches search + period + status + kiosk exactly.
    response = await export_post(
        client, q="abc 123", period="today", status="approved",
        kiosk=kiosk_one,
    )
    assert response.status_code == 200, response.text
    rows = csv_rows(response)
    assert rows[0][-2:] == ["payment_ref", "gateway_reference"]
    assert len(rows) == 2
    assert rows[1][-2:] == ["PAYREF01", "GW01-AAAA"]
    assert "ABC123" in rows[1]

    # CSV export is POST-only: a GET is refused, never a download.
    response = await client.get("/app/transactions/export")
    assert response.status_code == 405

    # The posted export matches the non-sensitive filters.
    response = await export_post(client, period="yesterday")
    rows = csv_rows(response)
    assert len(rows) == 2 and rows[1][-1] == "GW04-DDDD"

    response = await export_post(client, period="today", status="approved")
    rows = csv_rows(response)
    assert len(rows) == 4  # header + the three approved today

    # A posted export without a valid token is refused.
    response = await export_post(client, csrf="wrong")
    assert response.status_code == 400

    async with SessionLocal() as session:
        targets = (
            await session.execute(
                select(AuditLog.target).where(
                    AuditLog.action == "transactions.exported"
                )
            )
        ).scalars().all()
    assert targets
    assert any("filtered" in target for target in targets)
    for target in targets:
        assert "ABC123" not in target and "abc" not in target.lower()


# ------------------------------------------------------------- tenant scope
async def test_tenant_isolation_search_totals_duplicate_detail_and_csv(client):
    info_a, key_a, loc_a = await org_setup(
        email="a@example.test", org_name="A, UAB", location_name="A parking"
    )
    kiosk_a = await add_kiosk(info_a["org_id"], loc_a, "A kiosk")
    main_a = await seed(info_a["org_id"], key_a, kiosk_a, at=local_day(0, 9),
                        amount=500, ref="PAYREF01", gateway="GW-SHARED")

    info_b, key_b, loc_b = await org_setup(
        email="b@example.test", org_name="B, UAB", location_name="B parking"
    )
    kiosk_b = await add_kiosk(info_b["org_id"], loc_b, "B kiosk")
    main_b = await seed(info_b["org_id"], key_b, kiosk_b, at=local_day(0, 9),
                        amount=500, ref="PAYREF01", gateway="GW-SHARED")
    await seed(info_b["org_id"], key_b, kiosk_b, at=local_day(0, 9, 5),
               amount=500, ref="PAYREF02", gateway="GW-B-ONLY")

    await signin(client, "a@example.test")
    result = await search(client, "abc 123")
    assert "Showing newest 1 of 1" in result.text
    assert "5.00 EUR approved total" in result.text
    assert "B kiosk" not in result.text
    assert "GW-B-ONLY" not in result.text
    # B's second payment must not make A's page warn about a duplicate.
    assert "Possible duplicate" not in result.text

    detail_b = await client.get(f"/app/transactions/{main_b}")
    assert detail_b.status_code == 404
    detail_a = await client.get(f"/app/transactions/{main_a}")
    assert "No other payments for this vehicle plate" in detail_a.text
    assert "GW-B-ONLY" not in detail_a.text

    response = await export_post(client, q="abc 123")
    rows = csv_rows(response)
    assert len(rows) == 2
    assert "B kiosk" not in response.text
    assert "GW-B-ONLY" not in response.text

    # In B the same plate really is a duplicate today.
    await signin(client, "b@example.test")
    result = await search(client, "abc 123")
    assert "Showing newest 2 of 2" in result.text
    assert "Possible duplicate today at " in result.text


async def test_viewer_location_scope_totals_search_detail_and_duplicate(client):
    info, key_id, location_id = await org_setup()
    other_location = await add_location(info["org_id"], "Cafe, Kaunas")
    kiosk_one = await add_kiosk(info["org_id"], location_id, "Gate one")
    kiosk_two = await add_kiosk(info["org_id"], other_location, "Cafe till")
    org_id = info["org_id"]
    mine = await seed(org_id, key_id, kiosk_one, at=local_day(0, 9),
                      amount=500, gateway="GW-MINE")
    theirs = await seed(org_id, key_id, kiosk_two, at=local_day(0, 9, 5),
                        amount=500, gateway="GW-THEIRS")

    async with SessionLocal() as session:
        viewer = User(
            id=new_id(), email="viewer@example.test",
            password_hash=passwords.hash_password(PASSWORD),
        )
        session.add(viewer)
        await session.flush()
        membership = Membership(
            id=new_id(), organisation_id=org_id, user_id=viewer.id,
            role="viewer",
        )
        session.add(membership)
        await session.flush()
        session.add(MembershipLocation(
            membership_id=membership.id, location_id=location_id
        ))
        await session.commit()

    await signin(client, "viewer@example.test")
    page = await client.get("/app/transactions")
    assert "Showing newest 1 of 1" in page.text
    assert "GW-MINE" in page.text and "GW-THEIRS" not in page.text
    assert "Cafe till" not in page.text
    # The same plate and amount at the unseen location is no duplicate here.
    assert "Possible duplicate" not in page.text

    result = await search(client, "abc 123")
    assert "Showing newest 1 of 1" in result.text

    assert (await client.get(f"/app/transactions/{theirs}")).status_code == 404
    detail = await client.get(f"/app/transactions/{mine}")
    assert "No other payments for this vehicle plate" in detail.text
    assert "GW-THEIRS" not in detail.text

    # Export stays owner-only, posted form included.
    response = await export_post(client)
    assert response.status_code == 403
