"""Loophole fixes: demo/operator separation, invite lifecycle, audit
redaction, upload caps, POST-only CSV, plate-search controls, demo QR.
"""

import asyncio
import importlib.util
import json
import struct
import zlib
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import select

from conftest import (
    PASSWORD, accept_invite, accept_invite_attempt, csrf, first_location,
    form_csrf, make_org, signin, signin_attempt, signout,
)

from app.db import SessionLocal
from app.ids import new_id, sha256
from app.models import (
    AuditLog, Invitation, Kiosk, Location, Membership, Organisation,
    PaymentRequest, Transaction, User,
)
from app.routes import dash as dash_routes
from app.security import limits, passwords
from app.services import audit, orgs, screen
from app.settings import get_settings

ROOT = Path(__file__).resolve().parents[1]


async def _update_user(user_id, **fields):
    async with SessionLocal() as session:
        user = await session.get(User, user_id)
        for key, value in fields.items():
            setattr(user, key, value)
        await session.commit()
        return user


async def _update_org(org_id, **fields):
    async with SessionLocal() as session:
        org = await session.get(Organisation, org_id)
        for key, value in fields.items():
            setattr(org, key, value)
        await session.commit()
        return org


async def _make_demo_org(email="demo-owner@example.test", org_name="Demo Co"):
    info = await make_org(email=email, org_name=org_name)
    await _update_org(info["org_id"], is_demo=True)
    await _update_user(
        info["user_id"], is_demo=True, totp_demo_exempt=True,
        totp_enabled_at=None, totp_secret_enc=None,
    )
    return info


async def _make_operator(email="operator@example.test", **fields):
    async with SessionLocal() as session:
        user = User(
            id=new_id(), email=email,
            password_hash=passwords.hash_password(PASSWORD),
            is_operator=True, **fields,
        )
        session.add(user)
        await session.commit()
        return user.id


async def _invitation(org_id, invited_by, email, raw="invite-raw-token", **fields):
    async with SessionLocal() as session:
        invitation = Invitation(
            id=new_id(), organisation_id=org_id, email=email, role="viewer",
            token_hash=sha256(raw), invited_by=invited_by,
            expires_at=datetime.now(timezone.utc) + timedelta(days=7),
            **fields,
        )
        session.add(invitation)
        await session.commit()
        return invitation.id


async def _get(model, row_id):
    async with SessionLocal() as session:
        row = await session.get(model, row_id)
        if row is not None:
            await session.refresh(row)
            session.expunge(row)
        return row


async def _post_invite(client, raw, password=PASSWORD):
    """POST an invite directly (the GET page already shows a refusal)."""
    token = await form_csrf(client, "/signin")
    return await client.post(
        f"/invite/{raw}", data={"password": password, "csrf": token},
        follow_redirects=False,
    )


# --------------------------------------------------------------- seed / ops
async def test_seed_operator_is_separate_from_demo_owners(client):
    seed = importlib.util.spec_from_file_location("seed_security", ROOT / "scripts" / "seed.py")
    module = importlib.util.module_from_spec(seed)
    seed.loader.exec_module(module)
    demo_json = ROOT / ".demo.json"
    before = demo_json.read_bytes() if demo_json.exists() else None
    try:
        await module.main(force=True)
        demo = json.loads(demo_json.read_text(encoding="utf-8"))
    finally:
        if before is None:
            demo_json.unlink(missing_ok=True)
        else:
            demo_json.write_bytes(before)

    async with SessionLocal() as session:
        users = {
            row.email: row
            for row in (await session.execute(select(User))).scalars()
        }
        memberships = (await session.execute(select(Membership))).scalars().all()
    krantas = users["owner@krantas.test"]
    operator = users[demo["operator"]["email"]]
    assert krantas.is_demo and not krantas.is_operator
    assert operator.is_operator and not operator.is_demo
    assert not operator.totp_demo_exempt
    assert demo["operator"]["password"] != module.PASSWORD
    assert all(m.user_id != operator.id for m in memberships)

    # The public demo password (leaving out the new complexity rule) signs
    # into the demo, never into /ops.
    response = await signin(client, "owner@krantas.test", module.PASSWORD)
    assert response.headers["location"] == "/app"
    assert (await client.get("/ops")).status_code == 403
    await signout(client)

    response = await signin(
        client, demo["operator"]["email"], demo["operator"]["password"]
    )
    assert response.headers["location"] == "/ops"
    assert (await client.get("/ops")).status_code == 200


async def test_demo_flagged_operator_cannot_use_ops(client):
    info = await _make_demo_org()
    await _update_user(info["user_id"], is_operator=True)
    real = await make_org(email="real@example.test", org_name="Real Co")

    response = await signin(client, info["email"])
    assert response.headers["location"] == "/app"
    assert (await client.get("/ops")).status_code == 403
    page = await client.get("/app/transactions")
    refused = await client.post(
        f"/ops/organisations/{real['org_id']}/suspend",
        data={"csrf": csrf(page.text)},
    )
    assert refused.status_code == 403
    assert (await _get(Organisation, real["org_id"])).status == "active"


async def test_operator_cannot_mutate_demo_org_and_transitions_are_guarded(client):
    demo = await _make_demo_org()
    real = await make_org(email="real2@example.test", org_name="Real Two")
    await _make_operator()
    await signin(client, "operator@example.test")
    page = await client.get("/ops")
    token = csrf(page.text)

    for path in (
        f"/ops/organisations/{demo['org_id']}/suspend",
        f"/ops/organisations/{demo['org_id']}/plan",
    ):
        refused = await client.post(path, data={"csrf": token, "plan": "pro"})
        assert refused.status_code == 403
    assert (await _get(Organisation, demo["org_id"])).status == "active"

    suspended = await client.post(
        f"/ops/organisations/{real['org_id']}/suspend", data={"csrf": token}
    )
    assert suspended.status_code == 303
    again = await client.post(
        f"/ops/organisations/{real['org_id']}/suspend", data={"csrf": token}
    )
    assert again.status_code == 409
    resumed = await client.post(
        f"/ops/organisations/{real['org_id']}/reactivate", data={"csrf": token}
    )
    assert resumed.status_code == 303
    again = await client.post(
        f"/ops/organisations/{real['org_id']}/reactivate", data={"csrf": token}
    )
    assert again.status_code == 409


# --------------------------------------------------------------- reopen
async def test_owner_reopen_only_from_closed(client):
    info = await make_org()
    await signin(client)
    await _update_org(info["org_id"], status="suspended")

    page = await client.get("/app/settings")
    refused = await client.post(
        "/app/settings/reopen", data={"csrf": csrf(page.text)}
    )
    assert refused.status_code == 403
    assert (await _get(Organisation, info["org_id"])).status == "suspended"

    # Closing a suspended shop (to reopen it) is refused too.
    refused = await client.post(
        "/app/settings/close",
        data={"csrf": csrf(page.text), "confirm": "Evertas, UAB"},
    )
    assert refused.status_code == 400
    assert (await _get(Organisation, info["org_id"])).status == "suspended"

    await _update_org(info["org_id"], status="closed")
    closed_page = await client.get("/app/settings")
    reopened = await client.post(
        "/app/settings/reopen", data={"csrf": csrf(closed_page.text)}
    )
    assert reopened.status_code == 303
    assert (await _get(Organisation, info["org_id"])).status == "active"


# --------------------------------------------------------------- demo sandbox
async def test_demo_dashboard_mutations_default_deny(client):
    info = await _make_demo_org()
    location_id = None
    async with SessionLocal() as session:
        location = (
            await session.execute(
                select(Location).where(Location.organisation_id == info["org_id"])
            )
        ).scalars().first()
        location_id = location.id
        kiosk = Kiosk(
            id=new_id(), location_id=location.id,
            organisation_id=info["org_id"], name="Demo kiosk",
            secret_hash=b"x" * 32, status="active",
        )
        session.add(kiosk)
        await session.commit()
        kiosk_id = kiosk.id

    await signin(client, info["email"])
    page = await client.get("/app/transactions")
    token = csrf(page.text)

    attempts = [
        ("/app/locations", {"name": "New place"}),
        (f"/app/locations/{location_id}/rename", {"name": "Renamed"}),
        (f"/app/locations/{location_id}/deactivate", {}),
        (f"/app/locations/{location_id}/kiosks/new", {"name": "Demo new kiosk"}),
        ("/app/settings/name", {"name": "VoltGrid Charging"}),
        ("/app/settings/logo/remove", {}),
        ("/app/settings/close", {"confirm": "Demo Co"}),
        ("/app/users/invite", {"email": "new@example.test", "role": "owner"}),
        (f"/app/kiosks/{kiosk_id}/disable", {}),
        (f"/app/kiosks/{kiosk_id}/rotate", {}),
        ("/app/transactions/export", {}),
    ]
    for path, data in attempts:
        refused = await client.post(path, data={"csrf": token, **data})
        assert refused.status_code == 403, path
        assert "Demo account: changes are not allowed." in refused.text, path

    org = await _get(Organisation, info["org_id"])
    assert org.name == "Demo Co" and org.status == "active"
    assert (await _get(Kiosk, kiosk_id)).status == "active"
    assert (await _get(Location, location_id)).status == "active"

    # The one allowlisted read-only POST still works.
    searched = await client.post(
        "/app/transactions", data={"csrf": token, "q": "ABC123"}
    )
    assert searched.status_code == 200


async def test_reserved_demo_name_rename_blocked_for_real_org(client):
    info = await make_org()
    await signin(client)
    page = await client.get("/app/settings")
    refused = await client.post(
        "/app/settings/name",
        data={"csrf": csrf(page.text), "name": "  VoltGrid   Charging "},
    )
    assert refused.status_code == 400
    assert "reserved for the demo" in refused.text
    assert (await _get(Organisation, info["org_id"])).name == "Evertas, UAB"

    renamed = await client.post(
        "/app/settings/name",
        data={"csrf": csrf(page.text), "name": "Evertas Parking"},
    )
    assert renamed.status_code == 303
    assert (await _get(Organisation, info["org_id"])).name == "Evertas Parking"


# --------------------------------------------------------------- exempt entry
async def test_invite_creation_blocks_exempt_and_existing_member(client):
    info = await make_org()
    await _make_operator()
    await _make_demo_org(email="demo-person@example.test", org_name="Other Demo")
    await signin(client)
    page = await client.get("/app/users")
    token = csrf(page.text)
    location_id = await first_location(client)

    for email in ("operator@example.test", "demo-person@example.test",
                  info["email"]):
        refused = await client.post(
            "/app/users/invite",
            data={"csrf": token, "email": email, "role": "viewer",
                  "location_ids": [location_id]},
        )
        assert refused.status_code == 400, email
    async with SessionLocal() as session:
        invitations = (
            await session.execute(
                select(Invitation).where(
                    Invitation.organisation_id == info["org_id"]
                )
            )
        ).scalars().all()
    assert invitations == []


async def test_exempt_account_invite_accept_refused_and_burned(client):
    info = await make_org()
    demo = await _make_demo_org(email="demo-invitee@example.test",
                                 org_name="Invitee Demo")
    invitation_id = await _invitation(
        info["org_id"], info["user_id"], demo["email"], raw="exempt-link"
    )
    refused = await _post_invite(client, "exempt-link")
    assert refused.status_code == 400
    assert (await _get(Invitation, invitation_id)).used_at is not None
    async with SessionLocal() as session:
        membership = (
            await session.execute(
                select(Membership).where(
                    Membership.organisation_id == info["org_id"],
                    Membership.user_id == demo["user_id"],
                )
            )
        ).scalar_one_or_none()
    assert membership is None


async def test_exempt_account_cannot_choose_or_sign_into_real_org(client):
    demo = await _make_demo_org()
    second_demo = await make_org(email="second@example.test",
                                 org_name="Second Demo")
    await _update_org(second_demo["org_id"], is_demo=True)
    real = await make_org(email="real3@example.test", org_name="Real Three")
    async with SessionLocal() as session:
        for org_id in (second_demo["org_id"], real["org_id"]):
            session.add(Membership(
                id=new_id(), organisation_id=org_id,
                user_id=demo["user_id"], role="viewer",
            ))
        await session.commit()

    response = await signin(client, demo["email"])
    assert response.headers["location"] == "/signin/choose"
    page = await client.get("/signin/choose")
    assert "Demo Co" in page.text and "Second Demo" in page.text
    assert "Real Three" not in page.text
    refused = await client.post(
        "/signin/choose",
        data={"csrf": csrf(page.text), "organisation_id": real["org_id"]},
    )
    assert refused.status_code == 403

    # Direct sign-in with only a real membership is refused as well.
    lonely = await _make_demo_org(email="lonely-demo@example.test",
                                  org_name="Lonely Demo")
    await _update_org(lonely["org_id"], is_demo=False)
    client.cookies.clear()
    refused = await signin_attempt(client, lonely["email"], PASSWORD)
    assert refused.status_code == 403
    assert "cannot enter a real organisation" in refused.text


# --------------------------------------------------------------- invitations
async def test_invite_list_and_revoke_backend(client):
    info = await make_org()
    await signin(client)
    page = await client.get("/app/users")
    created = await client.post(
        "/app/users/invite",
        data={"csrf": csrf(page.text), "email": "pending@example.test",
              "role": "owner"},
    )
    assert created.status_code == 200
    async with SessionLocal() as session:
        invitation_id = (
            await session.execute(select(Invitation.id))
        ).scalar_one()
    link = created.text.split("/invite/")[1].split('"')[0].split("<")[0].strip()

    listing = await client.get("/app/users")
    assert "Pending invitations" in listing.text
    assert "pending@example.test" in listing.text
    assert f"/app/users/invitations/{invitation_id}/revoke" in listing.text

    revoked = await client.post(
        f"/app/users/invitations/{invitation_id}/revoke",
        data={"csrf": csrf(listing.text)},
    )
    assert revoked.status_code == 303
    assert (await _get(Invitation, invitation_id)).used_at is not None
    assert (await client.get(f"/invite/{link}")).status_code == 404

    listing = await client.get("/app/users")
    assert "pending@example.test" not in listing.text
    again = await client.post(
        f"/app/users/invitations/{invitation_id}/revoke",
        data={"csrf": csrf(listing.text)},
    )
    assert again.status_code == 400

    # A foreign invitation id is a 404, never a revoke.
    other = await make_org(email="other-owner@example.test", org_name="Other Co")
    foreign_id = await _invitation(
        other["org_id"], other["user_id"], "x@example.test", raw="foreign-link"
    )
    refused = await client.post(
        f"/app/users/invitations/{foreign_id}/revoke",
        data={"csrf": csrf(listing.text)},
    )
    assert refused.status_code == 404
    assert (await _get(Invitation, foreign_id)).used_at is None


async def test_invite_burns_already_member_and_bad_state(client):
    info = await make_org()

    # Already a member: refused and burned.
    invitation_id = await _invitation(
        info["org_id"], info["user_id"], info["email"], raw="member-link"
    )
    refused = await _post_invite(client, "member-link")
    assert refused.status_code == 400
    assert (await _get(Invitation, invitation_id)).used_at is not None

    # Suspended organisation: refused and burned.
    invitation_id = await _invitation(
        info["org_id"], info["user_id"], "new1@example.test", raw="susp-link"
    )
    await _update_org(info["org_id"], status="suspended")
    refused = await _post_invite(client, "susp-link")
    assert refused.status_code == 400
    assert (await _get(Invitation, invitation_id)).used_at is not None
    await _update_org(info["org_id"], status="active")

    # Inviter no longer an active owner: refused and burned.
    invitation_id = await _invitation(
        info["org_id"], info["user_id"], "new2@example.test", raw="inviter-link"
    )
    async with SessionLocal() as session:
        membership = (
            await session.execute(
                select(Membership).where(Membership.user_id == info["user_id"])
            )
        ).scalar_one()
        membership.role = "manager"
        await session.commit()
    refused = await _post_invite(client, "inviter-link")
    assert refused.status_code == 400
    assert (await _get(Invitation, invitation_id)).used_at is not None


async def test_invite_does_not_resurrect_deactivated_member(client):
    info = await make_org()
    async with SessionLocal() as session:
        user = User(
            id=new_id(), email="returning@example.test",
            password_hash=passwords.hash_password(PASSWORD),
        )
        session.add(user)
        await session.flush()
        membership = Membership(
            id=new_id(), organisation_id=info["org_id"], user_id=user.id,
            role="viewer",
            deactivated_at=datetime.now(timezone.utc),
        )
        session.add(membership)
        await session.commit()
        user_id, membership_id = user.id, membership.id

    # Issued before deactivation: refused and burned.
    old_id = await _invitation(
        info["org_id"], info["user_id"], "returning@example.test",
        raw="old-link",
    )
    async with SessionLocal() as session:
        invitation = await session.get(Invitation, old_id)
        invitation.created_at = datetime.now(timezone.utc) - timedelta(days=1)
        await session.commit()
    refused = await _post_invite(client, "old-link")
    assert refused.status_code == 400
    assert (await _get(Invitation, old_id)).used_at is not None
    assert (await _get(Membership, membership_id)).deactivated_at is not None

    # A fresh invitation after deactivation is the owner's way back.
    await _invitation(
        info["org_id"], info["user_id"], "returning@example.test",
        raw="fresh-link",
    )
    accepted = await accept_invite(
        client, "fresh-link", PASSWORD, email="returning@example.test"
    )
    assert accepted.headers["location"] == "/app"
    assert (await _get(Membership, membership_id)).deactivated_at is None


async def test_invite_single_use_conditional_and_duplicate_burned(client, db):
    info = await make_org()
    await signin(client)
    location_id = await first_location(client)
    page = await client.get("/app/users")
    token = csrf(page.text)
    for _ in range(2):
        created = await client.post(
            "/app/users/invite",
            data={"csrf": token, "email": "twice@example.test",
                  "role": "viewer", "location_ids": [location_id]},
        )
        assert created.status_code == 200
    async with SessionLocal() as session:
        invitations = (
            await session.execute(
                select(Invitation).order_by(Invitation.created_at)
            )
        ).scalars().all()
    assert len(invitations) == 2
    assert invitations[0].used_at is not None  # older link burned
    assert invitations[1].used_at is None

    # Parallel accepts of one link: exactly one membership.
    invitation_id = invitations[1].id
    async with SessionLocal() as session:
        user = User(
            id=new_id(), email="twice@example.test",
            password_hash=passwords.hash_password(PASSWORD),
        )
        session.add(user)
        await session.commit()
        user_id = user.id

    async def attempt():
        async with SessionLocal() as session:
            invitation = await session.get(Invitation, invitation_id)
            account = await session.get(User, user_id)
            try:
                await orgs.accept_invite(
                    session, invitation=invitation, user=account
                )
                return "ok"
            except orgs.InviteError:
                return "refused"

    results = await asyncio.gather(attempt(), attempt())
    assert sorted(results) == ["ok", "refused"]


# --------------------------------------------------------------- ops audit
async def test_ops_audit_redacts_tenant_emails(client, db):
    info = await make_org()
    await audit.write_platform(
        db, actor_user_id=info["user_id"], action="ops.shop_suspended",
        target="suspended by staff-secret@example.test",
    )
    db.add(AuditLog(
        id=new_id(), organisation_id=None, actor_user_id=info["user_id"],
        action="user.totp_enabled", target="old-row@example.test",
    ))
    await db.commit()
    async with SessionLocal() as session:
        rows = (
            await session.execute(
                select(AuditLog).where(AuditLog.organisation_id.is_(None))
            )
        ).scalars().all()
    assert all("@example.test" not in (row.target or "") for row in rows
               if row.action == "ops.shop_suspended")

    await _make_operator()
    await signin(client, "operator@example.test")
    page = await client.get("/ops")
    assert page.status_code == 200
    assert "staff-secret@example.test" not in page.text
    assert "old-row@example.test" not in page.text
    assert "[redacted]" in page.text
    assert info["email"] not in page.text


# --------------------------------------------------------------- uploads
def _png_header(width, height):
    def chunk(kind, data):
        return (
            struct.pack(">I", len(data)) + kind + data
            + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
        )

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IEND", b"")


def test_upload_pixel_and_byte_caps():
    with pytest.raises(screen.ImageError, match="too large"):
        screen.prepare(_png_header(10_000, 10_000), filename="big.png")
    with pytest.raises(screen.ImageError, match="too large"):
        screen.prepare_logo(_png_header(5_000, 5_000), filename="big.png")
    with pytest.raises(screen.ImageError):
        screen.prepare(b"x" * (screen.MAX_BYTES + 1), filename="big.jpg")
    with pytest.raises(screen.ImageError):
        screen.prepare_logo(b"x" * (screen.MAX_LOGO_BYTES + 1),
                            filename="big.jpg")


async def test_upload_read_is_capped_before_memory():
    class FakeUpload:
        filename = "big.jpg"

        def __init__(self):
            self.requested = None

        async def read(self, size=-1):
            self.requested = size
            return b"x" * size

    fake = FakeUpload()
    raw, _name = await dash_routes._read_upload(fake, screen.MAX_LOGO_BYTES)
    assert fake.requested == screen.MAX_LOGO_BYTES + 1
    assert len(raw) == screen.MAX_LOGO_BYTES + 1


# --------------------------------------------------------------- CSV + search
async def test_csv_export_post_only_with_csrf(client):
    await make_org()
    await signin(client)
    assert (await client.get("/app/transactions/export")).status_code == 405
    refused = await client.post("/app/transactions/export", data={})
    assert refused.status_code == 400  # CSRF
    page = await client.get("/app/transactions")
    exported = await client.post(
        "/app/transactions/export", data={"csrf": csrf(page.text)}
    )
    assert exported.status_code == 200
    assert exported.headers["content-type"].startswith("text/csv")


async def _seed_context_transaction(info, context_type, value):
    async with SessionLocal() as session:
        org = await session.get(Organisation, info["org_id"])
        location = (
            await session.execute(
                select(Location).where(Location.organisation_id == info["org_id"])
            )
        ).scalars().first()
        kiosk = Kiosk(
            id=new_id(), location_id=location.id,
            organisation_id=info["org_id"], name=f"Kiosk {context_type}",
            secret_hash=b"x" * 32, status="active",
            context_type=context_type, context_label="Vehicle plate",
        )
        session.add(kiosk)
        await session.flush()
        now = datetime.now(timezone.utc)
        row = PaymentRequest(
            id=new_id(), organisation_id=info["org_id"], kiosk_id=kiosk.id,
            ref=new_id(), amount_minor=500, currency="EUR",
            nonce=new_id() + new_id(), key_id=org.signing_key_id,
            issued_at=now, expires_at=now + timedelta(seconds=90),
            status="paid", context_type=context_type,
            context_label="Vehicle plate", context_value=value,
        )
        session.add(row)
        await session.flush()
        session.add(Transaction(
            id=new_id(), payment_request_id=row.id, reference=new_id(),
            status="approved", amount_minor=500, created_at=now,
        ))
        await session.commit()


async def test_plate_search_type_scope_no_audit_and_rate(client):
    info = await make_org()
    await _seed_context_transaction(info, "parking_plate", "ABC123")
    await _seed_context_transaction(info, "order_number", "ABC123")
    await signin(client)
    page = await client.get("/app/transactions")
    token = csrf(page.text)

    typed = await client.post(
        "/app/transactions",
        data={"csrf": token, "q": "abc 123", "context_type": "parking_plate"},
    )
    assert typed.status_code == 200
    assert "1 approved" in typed.text

    untyped = await client.post(
        "/app/transactions", data={"csrf": token, "q": "ABC123"}
    )
    assert "2 approved" in untyped.text

    # A plain search is a read, not an admin change: no Audit log entry.
    async with SessionLocal() as session:
        rows = (
            await session.execute(
                select(AuditLog).where(
                    AuditLog.action == "transactions.searched"
                )
            )
        ).scalars().all()
    assert rows == []

    # Exhaust the per-account search budget: the next search is 429.
    key = f"{info['org_id']}:{info['user_id']}"
    while limits.allow("staff_search", key):
        pass
    refused = await client.post(
        "/app/transactions", data={"csrf": token, "q": "ABC123"}
    )
    assert refused.status_code == 429


# --------------------------------------------------------------- demo QR
async def test_demo_qr_expiry_and_status(client):
    created = await client.post("/api/demo/code", json={})
    assert created.status_code == 200
    payload = created.json()
    qr = await client.get(payload["qr_url"])
    assert qr.status_code == 200
    assert qr.headers["x-signum-expires-at"] == str(payload["expires_at"])
    assert qr.headers["x-signum-demo-qr-status"] == "scanned"

    request_id = payload["qr_url"].split("/")[-1].removesuffix(".svg")
    async with SessionLocal() as session:
        row = await session.get(PaymentRequest, request_id)
        row.issued_at = datetime.now(timezone.utc) - timedelta(minutes=5)
        row.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        await session.commit()
    gone = await client.get(payload["qr_url"])
    assert gone.status_code == 410

    async with SessionLocal() as session:
        row = await session.get(PaymentRequest, request_id)
        row.expires_at = datetime.now(timezone.utc) + timedelta(seconds=60)
        row.status = "paid"
        await session.commit()
    gone = await client.get(payload["qr_url"])
    assert gone.status_code == 410
    assert gone.headers["x-signum-demo-qr-status"] == "paid"

    assert (await client.get("/api/demo/qr/UNKNOWN12345.svg")).status_code == 404
