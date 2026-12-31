"""SEC-19: a security event never stores the raw source address.

Only a short-lived hash of the normalised source network is kept: an IPv4
address as a /32, an IPv6 address as its /64. The hash rotates daily, is
salted per organisation, expires after 30 days, and the dashboard shows a
source reference (``src-`` plus ten hex digits) instead of an address.
Rate limits group by the same normalised network.
"""

import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import httpx
from sqlalchemy import select

from conftest import (
    BASE, enrol_kiosk, first_location, issue_code, make_org, signin, signin_attempt,
)

from app.ids import new_id
from app.main import app
from app.models import SecurityEvent
from app.security import ip
from app.services import events
from app.settings import get_settings

SECRET = "sec-19-test-secret-that-is-long-enough"
V6_PREFIX = "2001:db8:abcd:1234::/64"
HASH_RE = re.compile(r"^[0-9a-f]{16}$")
REF_RE = re.compile(r"^src-[0-9a-f]{10}$")


def client_from(host: str) -> httpx.AsyncClient:
    """A separate phone/browser arriving from one source address."""
    transport = httpx.ASGITransport(app=app, client=(host, 12345))
    return httpx.AsyncClient(transport=transport, base_url=BASE)


async def org_with_code(client) -> tuple[dict, dict]:
    org = await make_org()
    await signin(client)
    kiosk_id, secret = await enrol_kiosk(client, await first_location(client))
    return org, await issue_code(client, kiosk_id, secret)


async def scan_from(host: str, address: str):
    async with client_from(host) as phone:
        return await phone.get(address, follow_redirects=False)


async def all_events(db, kind: str | None = None) -> list[SecurityEvent]:
    stmt = select(SecurityEvent).order_by(SecurityEvent.created_at, SecurityEvent.id)
    if kind is not None:
        stmt = stmt.where(SecurityEvent.type == kind)
    return list((await db.execute(stmt)).scalars())


def seeded_event(org_id: str, **overrides) -> SecurityEvent:
    values = {
        "id": new_id(),
        "organisation_id": org_id,
        "type": "bad_signature",
        "source_ip": None,
        "source_hash": None,
        "source_hash_expires_at": None,
        "created_at": datetime.now(timezone.utc),
    }
    values.update(overrides)
    return SecurityEvent(**values)


def row_text(row: SecurityEvent) -> str:
    return repr({c.name: getattr(row, c.name) for c in SecurityEvent.__table__.columns})


# ------------------------------------------------------------- normalisation
def test_sec_19_normalisation_groups_ipv4_and_ipv6_sources():
    assert ip.HASH_TTL == timedelta(days=30)

    cases = [
        ("203.0.113.44", "203.0.113.44/32"),
        ("  203.0.113.44  ", "203.0.113.44/32"),
        ("203.0.113.44%eth0", "203.0.113.44/32"),
        # an IPv4-mapped IPv6 address is the IPv4 address it wraps
        ("::ffff:203.0.113.44", "203.0.113.44/32"),
        ("::ffff:cb00:712c", "203.0.113.44/32"),
        # every host in one IPv6 /64 is the same source network
        ("2001:db8:abcd:1234::1", V6_PREFIX),
        ("2001:db8:abcd:1234::2", V6_PREFIX),
        ("2001:0DB8:ABCD:1234:FFFF:FFFF:FFFF:FFFF", V6_PREFIX),
        (" 2001:db8:abcd:1234::9\n", V6_PREFIX),
        ("2001:db8:abcd:1234::2%eth0", V6_PREFIX),
        ("2001:db8:abcd:1235::1", "2001:db8:abcd:1235::/64"),
    ]
    for value, expected in cases:
        assert ip.normalize_address(value) == expected, value

    request = SimpleNamespace(client=SimpleNamespace(host="2001:db8:abcd:1234::1"))
    assert ip.client_address(request) == "2001:db8:abcd:1234::1"
    assert ip.client_address(SimpleNamespace(client=None)) is None


def test_sec_19_an_unusable_address_normalises_to_nothing():
    for value in (None, "", "   ", "not-an-ip", "999.1.1.1", "203.0.113.0/24",
                  "2001:db8:abcd:1234::/64", "010.0.0.1", "localhost", "1.2.3",
                  "[2001:db8:abcd:1234::1]", "203.0.113.44:1234"):
        assert ip.normalize_address(value) is None, value
        assert ip.source_hash(SECRET, "ORGAAAAAAAAA", value) is None, value


def test_sec_19_the_hash_rotates_daily_and_is_salted_per_organisation():
    day = date(2026, 12, 19)
    base = ip.source_hash(SECRET, "ORGAAAAAAAAA", "2001:db8:abcd:1234::1", day=day)
    assert HASH_RE.match(base)

    # same organisation, same network, same day: the same hash, host or not
    assert ip.source_hash(SECRET, "ORGAAAAAAAAA", "2001:db8:abcd:1234::99", day=day) == base
    assert ip.source_hash(SECRET, "ORGAAAAAAAAA", "2001:db8:abcd:1234::1", day=day) == base
    # an IPv4-mapped form hashes as the IPv4 address
    assert (ip.source_hash(SECRET, "ORGAAAAAAAAA", "::ffff:203.0.113.44", day=day)
            == ip.source_hash(SECRET, "ORGAAAAAAAAA", "203.0.113.44", day=day))

    # a new day, another secret, another organisation or another network
    # must not be linkable to the first hash
    assert ip.source_hash(SECRET, "ORGAAAAAAAAA", "2001:db8:abcd:1234::1",
                          day=day + timedelta(days=1)) != base
    assert ip.source_hash("another-secret", "ORGAAAAAAAAA",
                          "2001:db8:abcd:1234::1", day=day) != base
    assert ip.source_hash(SECRET, "ORGBBBBBBBBB", "2001:db8:abcd:1234::1", day=day) != base
    assert ip.source_hash(SECRET, "ORGAAAAAAAAA", "2001:db8:abcd:1235::1", day=day) != base

    # without a day, today (UTC) is used
    before = datetime.now(timezone.utc).date()
    default = ip.source_hash(SECRET, "ORGAAAAAAAAA", "203.0.113.44")
    after = datetime.now(timezone.utc).date()
    assert default in {
        ip.source_hash(SECRET, "ORGAAAAAAAAA", "203.0.113.44", day=before),
        ip.source_hash(SECRET, "ORGAAAAAAAAA", "203.0.113.44", day=after),
    }


# ------------------------------------------------------------------ the row
async def test_sec_19_a_refusal_stores_a_hash_and_never_the_raw_address(client, db):
    org, data = await org_with_code(client)

    first = await scan_from("2001:db8:abcd:1234::1", data["address"])
    assert first.status_code == 303
    assert await all_events(db) == []

    before = datetime.now(timezone.utc)
    second = await scan_from("2001:db8:abcd:1234::2", data["address"])
    after = datetime.now(timezone.utc)
    assert second.status_code == 200
    assert second.headers["X-Refusal-Reason"] == "used"

    rows = await all_events(db, "code_second_device")
    assert len(rows) == 1
    row = rows[0]
    assert row.organisation_id == org["org_id"]
    assert row.source_ip is None
    assert HASH_RE.match(row.source_hash)
    assert row.source_ref == f"src-{row.source_hash[:10]}"
    assert REF_RE.match(row.source_ref)
    assert before + timedelta(days=29) < row.source_hash_expires_at
    assert row.source_hash_expires_at < after + timedelta(days=31)

    for raw in ("2001:db8:abcd:1234::1", "2001:db8:abcd:1234::2",
                "2001:db8:abcd:1234", V6_PREFIX):
        assert raw not in row_text(row)


async def test_sec_19_the_dashboard_shows_a_source_ref_not_an_address(client, db):
    org, data = await org_with_code(client)
    assert (await scan_from("2001:db8:abcd:1234::1", data["address"])).status_code == 303
    assert (await scan_from("2001:db8:abcd:1234::2", data["address"])).status_code == 200
    await events.log(
        db, type=events.BAD_SIGNATURE, organisation_id=org["org_id"],
        source_address="203.0.113.44", secret=get_settings().session_secret,
        now=datetime.now(timezone.utc),
    )
    await db.commit()
    db.expire_all()

    rows = await all_events(db)
    assert len(rows) == 2
    refs = [row.source_ref for row in rows]
    assert all(REF_RE.match(ref) for ref in refs)

    # The security events page keeps source refs in collapsed Details only;
    # the overview no longer shows a raw source reference table.
    page = await client.get("/app/security-events")
    assert page.status_code == 200
    for ref in refs:
        assert ref in page.text
    overview = await client.get("/app")
    assert overview.status_code == 200
    for ref in refs:
        assert ref not in overview.text
        for raw in ("2001:db8:abcd:1234::1", "2001:db8:abcd:1234::2",
                    "2001:db8:abcd:1234", "203.0.113.44", "203.0.113"):
            assert raw not in page.text, (path, raw)
        assert "source address" not in page.text.lower(), path
    events_page = await client.get("/app/security-events")
    assert "connection code" in events_page.text.lower()


async def test_sec_19_legacy_and_expired_sources_stay_masked(client, db):
    org = await make_org()
    await signin(client)
    now = datetime.now(timezone.utc)
    db.add_all([
        # a row from before SEC-19: raw address, no hash
        seeded_event(org["org_id"], source_ip="198.51.100.23"),
        # a hash whose 30 days are over
        seeded_event(org["org_id"], source_hash="abcdef0123456789",
                     source_hash_expires_at=now - timedelta(hours=1)),
    ])
    await db.commit()
    db.expire_all()

    for row in await all_events(db):
        assert not row.source_ref
    # a hash with no expiry at all fails closed too (the table's check
    # constraint will not even store one, so this is the property alone)
    assert not seeded_event(org["org_id"], source_hash="1234567890abcdef").source_ref
    fresh = seeded_event(org["org_id"], source_hash="0123456789abcdef",
                         source_hash_expires_at=now + timedelta(days=1))
    assert fresh.source_ref == "src-0123456789"

    for path in ("/app/security-events", "/app"):
        page = await client.get(path)
        assert page.status_code == 200, path
        for raw in ("198.51.100.23", "abcdef0123456789", "src-abcdef0123"):
            assert raw not in page.text, (path, raw)


async def test_sec_19_writing_an_event_purges_expired_hashes(client, db):
    org = await make_org()
    now = datetime.now(timezone.utc).replace(microsecond=0)
    expired = seeded_event(org["org_id"], source_hash="aaaaaaaaaaaaaaaa",
                           source_hash_expires_at=now - timedelta(days=1))
    kept = seeded_event(org["org_id"], source_hash="bbbbbbbbbbbbbbbb",
                        source_hash_expires_at=now + timedelta(days=10))
    ancient = seeded_event(org["org_id"], source_hash="cccccccccccccccc",
                           source_hash_expires_at=now - timedelta(days=370),
                           created_at=now - timedelta(days=400))
    db.add_all([expired, kept, ancient])
    await db.commit()
    expired_id, kept_id, ancient_id = expired.id, kept.id, ancient.id

    new = await events.log(
        db, type=events.BAD_SIGNATURE, organisation_id=org["org_id"],
        source_address="203.0.113.44", secret=SECRET, now=now,
    )
    new_id = new.id
    await db.commit()
    db.expire_all()

    rows = {row.id: row for row in await all_events(db)}
    # the expired hash is nulled but the event itself is retained
    assert rows[expired_id].source_hash is None
    assert rows[expired_id].source_hash_expires_at is None
    assert not rows[expired_id].source_ref
    # an unexpired hash is untouched
    assert rows[kept_id].source_hash == "bbbbbbbbbbbbbbbb"
    assert rows[kept_id].source_hash_expires_at == now + timedelta(days=10)
    # and an event over a year old is deleted outright
    assert ancient_id not in rows
    # and the new row carries a fresh hash with a fresh 30 days
    assert HASH_RE.match(rows[new_id].source_hash)
    assert rows[new_id].source_ip is None
    assert rows[new_id].source_hash_expires_at == now + timedelta(days=30)


async def test_sec_19_an_invalid_client_address_still_refuses_cleanly(client, db):
    _org, data = await org_with_code(client)
    assert (await scan_from("198.51.100.10", data["address"])).status_code == 303

    refused = await scan_from("not-an-ip", data["address"])
    assert refused.status_code == 200
    assert refused.headers["X-Refusal-Reason"] == "used"

    rows = await all_events(db, "code_second_device")
    assert len(rows) == 1
    assert rows[0].source_ip is None
    assert rows[0].source_hash is None
    assert rows[0].source_hash_expires_at is None
    assert not rows[0].source_ref
    assert "not-an-ip" not in row_text(rows[0])


# --------------------------------------------------------------- rate limits
async def test_sec_19_rate_limits_group_by_the_source_network():
    # the key is the normalised network, so one /64 shares one budget
    assert ip.rate_key("203.0.113.44") == "203.0.113.44/32"
    assert ip.rate_key("::ffff:203.0.113.44") == "203.0.113.44/32"
    assert ip.rate_key("2001:db8:abcd:1234::1") == V6_PREFIX
    assert ip.rate_key("2001:db8:abcd:1234::2") == ip.rate_key("2001:db8:abcd:1234::1")
    assert ip.rate_key("2001:db8:abcd:1235::1") != ip.rate_key("2001:db8:abcd:1234::1")
    # junk is hashed, never echoed, and different junk stays different
    assert ip.rate_key("not-an-ip") == ip.rate_key("not-an-ip")
    assert "not-an-ip" not in ip.rate_key("not-an-ip")
    assert ip.rate_key("not-an-ip") != ip.rate_key("also-not-an-ip")
    assert ip.rate_key(None) == "unknown"

    statuses = []
    for host in range(1, 11):
        async with client_from(f"2001:db8:abcd:1234::{host:x}") as phone:
            response = await signin_attempt(
                phone, "nobody@example.test", "a wrong password", follow_redirects=False
            )
        statuses.append(response.status_code)
    assert statuses == [400] * 10

    # the eleventh attempt from the same /64 is limited, host notwithstanding
    async with client_from("2001:db8:abcd:1234::b") as phone:
        limited = await signin_attempt(
            phone, "nobody@example.test", "a wrong password", follow_redirects=False
        )
    assert limited.status_code == 429

    # a different /64 has its own budget
    async with client_from("2001:db8:abcd:9999::1") as phone:
        other = await signin_attempt(
            phone, "nobody@example.test", "a wrong password", follow_redirects=False
        )
    assert other.status_code == 400


# ------------------------------------------------------------------- wording
async def test_sec_19_the_privacy_page_and_templates_name_no_address(client):
    page = await client.get("/privacy")
    assert page.status_code == 200
    text = page.text.lower()
    assert "connection code" in text
    assert "hash" in text
    assert "not stored" in text
    assert "30 days" in text
    assert "source address" not in text

    templates = Path(__file__).resolve().parents[1] / "app" / "templates"
    offenders = [
        str(path.relative_to(templates))
        for path in sorted(templates.rglob("*.html"))
        if "source_ip" in path.read_text(encoding="utf-8")
    ]
    assert offenders == []
    assert any(
        "source_ref" in path.read_text(encoding="utf-8")
        for path in templates.rglob("*.html")
    )
