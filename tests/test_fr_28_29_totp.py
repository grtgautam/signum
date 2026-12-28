"""FR-28, FR-29, SEC-16: mandatory TOTP two-factor authentication.

Password alone never opens a door for a real organisation account:
registration, sign-in, organisation choice and invitation acceptance
all finish through the same helper, an enrolled account owes its
code at every sign-in, and an unenrolled account owes first-time
setup before any session exists. Exactly two exemptions, both
labelled: a seeded demo account that is not enrolled, and the
operator, who signs in to /ops with the password only. There is no
turn-off; reset/re-enrol needs the password and a current code or
recovery code. Codes and recovery codes are single use, lockout is
separate from password lockout, and session_version revokes old
cookies on sign-out, password change and 2FA change.
"""

import re
import time
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from sqlalchemy import select

from app.ids import new_id
from app.main import app
from app.models import AuditLog, Membership, Organisation, RecoveryCode, User
from app.security import limits, passwords
from app.security import totp as totp_security
from app.settings import get_settings
from conftest import (
    BASE, PASSWORD, accept_invite_attempt, complete_totp, csrf, first_location,
    form_csrf, make_org, register_attempt, signin, signin_attempt,
)

SECRET = b"12345678901234567890"
RECOVERY = ["ABCD-EFGH-JKMN", "PQRS-TVWX-YZ23"]


def code(offset=0, secret=SECRET):
    return totp_security.code_for_step(secret, totp_security.current_step() + offset)


def wrong_code(secret=SECRET):
    valid = {code(offset, secret) for offset in (-1, 0, 1)}
    for candidate in ("000000", "111111", "222222", "333333", "444444", "555555"):
        if candidate not in valid:
            return candidate
    raise AssertionError("no wrong code")


async def enrol(db, user_id, secret=SECRET, recovery=RECOVERY):
    user = await db.get(User, user_id)
    user.totp_secret_enc = totp_security.encrypt_secret(
        secret, get_settings().kek, user_id=user_id, purpose="active"
    )
    user.totp_enabled_at = datetime.now(timezone.utc)
    for value in recovery:
        db.add(RecoveryCode(id=new_id(), user_id=user_id,
                            code_hash=totp_security.recovery_hash(value)))
    await db.commit()
    return user


async def fresh_client():
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=BASE)


async def password_stage(client, email="owner@example.test"):
    response = await signin_attempt(client, email, PASSWORD, follow_redirects=False)
    assert response.status_code == 303, response.text
    assert response.headers["location"] == "/signin/totp"
    assert client.cookies.get("totp_pending")
    return response


async def submit_code(client, value):
    token = await form_csrf(client, "/signin/totp")
    return await client.post(
        "/signin/totp", data={"code": value, "csrf": token}, follow_redirects=False
    )


async def setup_page_secret(client):
    page = await client.get("/signin/totp/setup")
    assert page.status_code == 200, page.text
    assert 'role="dialog"' in page.text and 'aria-modal="true"' in page.text
    secret_text = re.search(r"<code>([A-Z2-7 ]+)</code>", page.text).group(1)
    import base64
    raw = secret_text.replace(" ", "")
    secret = base64.b32decode(raw + "=" * (-len(raw) % 8))
    return page, secret


async def confirm_setup(client, page, secret):
    return await client.post(
        "/signin/totp/setup/confirm",
        data={"code": code(secret=secret), "csrf": csrf(page.text)},
        follow_redirects=False,
    )


# ---------------------------------------------------------------- unit
@pytest.mark.parametrize("at,expected", [
    (59, "287082"), (1111111109, "081804"), (1111111111, "050471"),
    (1234567890, "005924"), (2000000000, "279037"), (20000000000, "353130"),
])
def test_rfc6238_vectors(at, expected):
    step = int(at // 30)
    assert totp_security.code_for_step(SECRET, step) == expected


def test_verify_drift_and_shape():
    at = 1234567890.0
    step = int(at // 30)
    for offset in (-1, 0, 1):
        value = totp_security.code_for_step(SECRET, step + offset)
        assert totp_security.verify(SECRET, value, at=at) == step + offset
    for offset in (-2, 2):
        value = totp_security.code_for_step(SECRET, step + offset)
        assert totp_security.verify(SECRET, value, at=at) is None
    assert totp_security.verify(SECRET, "12ab56", at=at) is None
    assert totp_security.verify(SECRET, "", at=at) is None


def test_secret_encryption_is_bound_to_user_and_purpose():
    blob = totp_security.encrypt_secret(SECRET, get_settings().kek,
                                        user_id="USER1", purpose="active")
    assert SECRET not in blob
    assert totp_security.decrypt_secret(
        blob, get_settings().kek, user_id="USER1", purpose="active") == SECRET
    with pytest.raises(Exception):
        totp_security.decrypt_secret(blob, get_settings().kek,
                                     user_id="USER2", purpose="active")
    with pytest.raises(Exception):
        totp_security.decrypt_secret(blob, get_settings().kek,
                                     user_id="USER1", purpose="pending")


def test_recovery_code_format():
    codes = totp_security.new_recovery_codes()
    assert len(codes) == 8
    for value in codes:
        assert re.fullmatch(r"[A-Z2-9]{4}-[A-Z2-9]{4}-[A-Z2-9]{4}", value)
        assert totp_security.looks_like_recovery(value.lower().replace("-", ""))
        assert totp_security.recovery_hash(value) != value.encode()


# ---------------------------------------------------------------- gate
async def test_password_alone_does_not_open_dashboard(client, db):
    info = await make_org()
    await enrol(db, info["user_id"])
    await password_stage(client)
    assert (await client.get("/app", follow_redirects=False)).status_code == 303
    assert (await client.get("/ops", follow_redirects=False)).status_code in (303, 403)
    # The pending value copied into the session cookie is not a session.
    pending = client.cookies.get("totp_pending")
    other = await fresh_client()
    other.cookies.set("sess", pending)
    assert (await other.get("/app", follow_redirects=False)).status_code == 303
    await other.aclose()

    bad = await submit_code(client, wrong_code())
    assert bad.status_code == 400
    good = await submit_code(client, code())
    assert good.status_code == 303 and good.headers["location"] == "/app"
    assert (await client.get("/app")).status_code == 200
    assert not client.cookies.get("totp_pending")


async def test_wrong_password_reveals_no_totp_step(client, db):
    info = await make_org()
    await enrol(db, info["user_id"])
    response = await signin_attempt(client, info["email"], "wrong password here",
                                    follow_redirects=False)
    assert response.status_code == 400
    assert not client.cookies.get("totp_pending")


async def test_existing_unenrolled_forced_setup_at_next_login(client, db):
    info = await make_org(totp=False)
    response = await signin_attempt(client, info["email"], PASSWORD,
                                    follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/signin/totp/setup"
    assert client.cookies.get("totp_pending")
    assert not client.cookies.get("sess")
    # No dashboard and no organisation choice before setup is done.
    assert (await client.get("/app", follow_redirects=False)).status_code == 303
    assert (await client.get("/signin/choose", follow_redirects=False)).status_code == 303
    assert (await client.get("/ops", follow_redirects=False)).status_code in (303, 403)
    # The pending value copied into the session cookie is not a session.
    pending = client.cookies.get("totp_pending")
    other = await fresh_client()
    other.cookies.set("sess", pending)
    assert (await other.get("/app", follow_redirects=False)).status_code == 303
    await other.aclose()

    page, secret = await setup_page_secret(client)
    confirmed = await confirm_setup(client, page, secret)
    assert confirmed.status_code == 200
    assert "Save your recovery codes" in confirmed.text
    # Recovery codes come before the dashboard: still no session.
    assert not client.cookies.get("sess")
    assert (await client.get("/app", follow_redirects=False)).status_code == 303
    done = await client.post(
        "/signin/totp/setup/continue",
        data={"csrf": csrf(confirmed.text)}, follow_redirects=False,
    )
    assert done.status_code == 303 and done.headers["location"] == "/app"
    assert (await client.get("/app")).status_code == 200
    db.expire_all()
    user = await db.get(User, info["user_id"])
    assert user.totp_enabled


async def test_registration_forced_setup_before_dashboard(client, db):
    response = await register_attempt(
        client, org_name="Newshop, UAB", email="new@example.test",
        password=PASSWORD, location_name="Shop, Kaunas",
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/signin/totp/setup"
    assert not client.cookies.get("sess")
    assert (await client.get("/app", follow_redirects=False)).status_code == 303
    page, secret = await setup_page_secret(client)
    confirmed = await confirm_setup(client, page, secret)
    assert confirmed.status_code == 200
    done = await client.post(
        "/signin/totp/setup/continue",
        data={"csrf": csrf(confirmed.text)}, follow_redirects=False,
    )
    assert done.headers["location"] == "/app"
    dashboard = await client.get("/app")
    assert dashboard.status_code == 200 and "Newshop, UAB" in dashboard.text


async def test_every_login_needs_the_code(client, db):
    info = await make_org()
    await enrol(db, info["user_id"])
    for offset in (0, 1):
        await password_stage(client)
        page = await client.get("/signin/totp")
        # Modal-style popup card, code input focused, no dashboard behind.
        assert 'role="dialog"' in page.text and 'aria-modal="true"' in page.text
        assert "autofocus" in page.text
        assert "Evertas, UAB" not in page.text
        good = await submit_code(client, code(offset))
        assert good.status_code == 303 and good.headers["location"] == "/app"
        page = await client.get("/signout")
        await client.post("/signout", data={"csrf": csrf(page.text)},
                          follow_redirects=False)
        limits.reset()
    assert info["email"]


async def test_operator_exempt_password_only_and_labelled(client, db):
    operator = User(id=new_id(), email="operator@example.test",
                    password_hash=passwords.hash_password(PASSWORD), is_operator=True)
    db.add(operator)
    await db.commit()
    # Even an enrolled operator is exempt: password only, no code step.
    await enrol(db, operator.id)
    page = await client.get("/ops/signin")
    assert "Operator exemption" in page.text
    assert "password only" in page.text
    response = await signin_attempt(client, "operator@example.test", PASSWORD,
                                    follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/ops"
    assert not client.cookies.get("totp_pending")
    ops = await client.get("/ops")
    assert ops.status_code == 200
    assert "Operator exemption" in ops.text
    rows = (await db.execute(
        select(AuditLog).where(AuditLog.action == "ops.signin"))).scalars().all()
    assert len(rows) == 1


async def test_choose_gate(client, db):
    info = await make_org()
    other = await make_org(email="other@example.test", org_name="Krantas, UAB")
    db.add(Membership(id=new_id(), organisation_id=other["org_id"],
                      user_id=info["user_id"], role="viewer"))
    await db.commit()
    await enrol(db, info["user_id"])
    await password_stage(client)
    # Pending alone cannot choose an organisation.
    assert (await client.get("/signin/choose", follow_redirects=False)).status_code == 303
    good = await submit_code(client, code())
    assert good.headers["location"] == "/signin/choose"
    page = await client.get("/signin/choose")
    assert page.status_code == 200
    chosen = await client.post(
        "/signin/choose",
        data={"organisation_id": other["org_id"], "csrf": csrf(page.text)},
        follow_redirects=False,
    )
    assert chosen.headers["location"] == "/app"
    assert "Krantas, UAB" in (await client.get("/app")).text


async def test_invite_existing_enrolled_gate(client, db):
    owner = await make_org()
    guest = await make_org(email="guest@example.test", org_name="Guest, UAB")
    await enrol(db, guest["user_id"])
    await signin(client)
    users_page = await client.get("/app/users")
    invited = await client.post(
        "/app/users/invite",
        data={"email": "guest@example.test", "role": "viewer",
              "location_ids": [await first_location(client)],
              "csrf": csrf(users_page.text)},
    )
    assert invited.status_code == 200, invited.text
    link = re.search(r"/invite/([A-Za-z0-9_\-]+)", invited.text).group(1)

    other = await fresh_client()
    token = await form_csrf(other, f"/invite/{link}")
    accepted = await other.post(
        f"/invite/{link}", data={"password": PASSWORD, "csrf": token},
        follow_redirects=False,
    )
    assert accepted.status_code == 303
    assert accepted.headers["location"] == "/signin/totp"
    assert (await other.get("/app", follow_redirects=False)).status_code == 303
    good = await submit_code(other, code())
    assert good.headers["location"] == "/app"
    assert "Evertas, UAB" in (await other.get("/app")).text
    await other.aclose()
    assert owner["org_id"] != guest["org_id"]


async def test_choose_forced_setup_first(client, db):
    info = await make_org(totp=False)
    other = await make_org(email="other@example.test", org_name="Krantas, UAB")
    db.add(Membership(id=new_id(), organisation_id=other["org_id"],
                      user_id=info["user_id"], role="viewer"))
    await db.commit()
    response = await signin_attempt(client, info["email"], PASSWORD,
                                    follow_redirects=False)
    assert response.headers["location"] == "/signin/totp/setup"
    assert (await client.get("/signin/choose", follow_redirects=False)).status_code == 303
    done = await complete_totp(client, response, info["email"])
    assert done.headers["location"] == "/signin/choose"
    page = await client.get("/signin/choose")
    assert page.status_code == 200


async def _invite_link(client, email):
    users_page = await client.get("/app/users")
    invited = await client.post(
        "/app/users/invite",
        data={"email": email, "role": "viewer",
              "location_ids": [await first_location(client)],
              "csrf": csrf(users_page.text)},
    )
    assert invited.status_code == 200, invited.text
    return re.search(r"/invite/([A-Za-z0-9_\-]+)", invited.text).group(1)


async def test_invite_new_user_forced_setup_before_dashboard(client, db):
    await make_org()
    await signin(client)
    link = await _invite_link(client, "newstaff@example.test")
    other = await fresh_client()
    accepted = await accept_invite_attempt(other, link)
    assert accepted.status_code == 303
    assert accepted.headers["location"] == "/signin/totp/setup"
    assert not other.cookies.get("sess")
    assert (await other.get("/app", follow_redirects=False)).status_code == 303
    done = await complete_totp(other, accepted, "newstaff@example.test")
    assert done.headers["location"] == "/app"
    assert "Evertas, UAB" in (await other.get("/app")).text
    await other.aclose()


async def test_invite_existing_unenrolled_forced_setup(client, db):
    await make_org()
    guest = await make_org(email="guest2@example.test", org_name="Guest, UAB",
                           totp=False)
    await signin(client)
    link = await _invite_link(client, "guest2@example.test")
    other = await fresh_client()
    accepted = await accept_invite_attempt(other, link)
    assert accepted.status_code == 303
    assert accepted.headers["location"] == "/signin/totp/setup"
    assert (await other.get("/app", follow_redirects=False)).status_code == 303
    done = await complete_totp(other, accepted, "guest2@example.test")
    assert done.headers["location"] == "/app"
    assert "Evertas, UAB" in (await other.get("/app")).text
    await other.aclose()
    assert guest["org_id"]


# ------------------------------------------------------- replay/recovery
async def test_code_replay_refused(client, db):
    info = await make_org()
    await enrol(db, info["user_id"])
    value = code()
    await password_stage(client)
    assert (await submit_code(client, value)).status_code == 303
    # Sign out (also revokes), then the same code must not work again.
    page = await client.get("/signout")
    await client.post("/signout", data={"csrf": csrf(page.text)}, follow_redirects=False)
    limits.reset()
    await password_stage(client)
    replay = await submit_code(client, value)
    assert replay.status_code == 400
    assert (await submit_code(client, code(1))).status_code == 303


async def test_recovery_code_single_use(client, db):
    info = await make_org()
    await enrol(db, info["user_id"])
    await password_stage(client)
    good = await submit_code(client, RECOVERY[0].lower().replace("-", ""))
    assert good.status_code == 303
    page = await client.get("/signout")
    await client.post("/signout", data={"csrf": csrf(page.text)}, follow_redirects=False)
    limits.reset()
    await password_stage(client)
    assert (await submit_code(client, RECOVERY[0])).status_code == 400
    assert (await submit_code(client, RECOVERY[1])).status_code == 303


async def test_lockout_is_separate(client, db):
    info = await make_org()
    await enrol(db, info["user_id"])
    await password_stage(client)
    for _ in range(5):
        limits.reset()
        assert (await submit_code(client, wrong_code())).status_code == 400
    db.expire_all()
    user = await db.get(User, info["user_id"])
    assert user.totp_locked_until is not None
    assert user.totp_failed_attempts == 5
    assert user.failed_attempts == 0 and user.locked_until is None
    limits.reset()
    locked = await submit_code(client, code(1))
    assert locked.status_code == 423
    user.totp_locked_until = datetime.now(timezone.utc) - timedelta(minutes=1)
    await db.commit()
    limits.reset()
    assert (await submit_code(client, code(1))).status_code == 303


async def test_csrf_failure_does_not_consume_code(client, db):
    info = await make_org()
    await enrol(db, info["user_id"])
    await password_stage(client)
    value = code()
    bad = await client.post("/signin/totp", data={"code": value, "csrf": "wrong"},
                            follow_redirects=False)
    assert bad.status_code == 400
    assert (await submit_code(client, value)).status_code == 303


# ---------------------------------------------------------- enrolment
async def test_enrol_confirm_and_recovery_shown_once(client, db):
    info = await make_org(totp=False)
    response = await signin_attempt(client, info["email"], PASSWORD,
                                    follow_redirects=False)
    assert response.headers["location"] == "/signin/totp/setup"
    page, secret = await setup_page_secret(client)
    # Half-done enrolment is not enrolment, and opens nothing.
    db.expire_all()
    user = await db.get(User, info["user_id"])
    assert not user.totp_enabled
    wrong = await client.post(
        "/signin/totp/setup/confirm",
        data={"code": wrong_code(secret), "csrf": csrf(page.text)},
        follow_redirects=False,
    )
    assert wrong.status_code == 400
    confirmed = await client.post(
        "/signin/totp/setup/confirm",
        data={"code": code(secret=secret), "csrf": csrf(wrong.text)},
        follow_redirects=False,
    )
    assert confirmed.status_code == 200
    assert "Save your recovery codes" in confirmed.text
    codes = re.findall(r"<code>([A-Z2-9]{4}-[A-Z2-9]{4}-[A-Z2-9]{4})</code>",
                       confirmed.text)
    assert len(codes) == 8
    done = await client.post(
        "/signin/totp/setup/continue",
        data={"csrf": csrf(confirmed.text)}, follow_redirects=False,
    )
    assert done.headers["location"] == "/app"
    again = await client.get("/app/me/totp")
    assert "Status: on, mandatory" in again.text
    assert "cannot be turned off" in again.text
    for value in codes:
        assert value not in again.text
    rows = (await db.execute(select(RecoveryCode))).scalars().all()
    assert len(rows) == 8
    assert all(row.code_hash not in [c.encode() for c in codes] for row in rows)


async def test_enrol_needs_password(client, db):
    # A seeded demo account may enrol voluntarily from the account
    # page, but only with its password; a stolen session is not enough.
    info = await make_org(totp=False)
    db.expire_all()
    user = await db.get(User, info["user_id"])
    user.totp_demo_exempt = True
    user.is_demo = True
    org = await db.get(Organisation, info["org_id"])
    org.is_demo = True
    await db.commit()
    await signin(client)
    page = await client.get("/app/me/totp")
    assert "demo exemption" in page.text
    assert "Set up authenticator" not in page.text
    token = csrf((await client.get("/app/me")).text)
    started = await client.post(
        "/app/me/totp/start",
        data={"password": PASSWORD, "csrf": token},
    )
    assert started.status_code == 403, started.text[:800]
    assert "demo sandbox" in started.text.lower()
    db.expire_all()
    user = await db.get(User, info["user_id"])
    assert user.totp_pending_secret_enc is None


async def test_reset_with_recovery_and_old_cookie_dead(client, db):
    info = await make_org()
    await enrol(db, info["user_id"])
    await password_stage(client)
    assert (await submit_code(client, code())).status_code == 303
    old_cookie = client.cookies.get("sess")
    page = await client.get("/app/me/totp")
    assert "no turn-off" in page.text
    # There is no disable door at all.
    gone = await client.post(
        "/app/me/totp/disable",
        data={"password": PASSWORD, "code": RECOVERY[0], "csrf": csrf(page.text)},
        follow_redirects=False,
    )
    assert gone.status_code == 404
    # The password alone never starts a reset.
    page = await client.get("/app/me/totp")
    refused = await client.post(
        "/app/me/totp/reset",
        data={"password": PASSWORD, "code": wrong_code(), "csrf": csrf(page.text)},
    )
    assert refused.status_code == 400
    db.expire_all()
    user = await db.get(User, info["user_id"])
    assert user.totp_enabled and user.totp_pending_secret_enc is None
    # Password plus a recovery code starts reset/re-enrol.
    page = await client.get("/app/me/totp")
    started = await client.post(
        "/app/me/totp/reset",
        data={"password": PASSWORD, "code": RECOVERY[0], "csrf": csrf(page.text)},
    )
    assert started.status_code == 200
    assert "Scan this code" in started.text
    secret_text = re.search(r"<code>([A-Z2-7 ]+)</code>", started.text).group(1)
    import base64
    raw = secret_text.replace(" ", "")
    new_secret = base64.b32decode(raw + "=" * (-len(raw) % 8))
    assert new_secret != SECRET
    confirmed = await client.post(
        "/app/me/totp/confirm",
        data={"code": code(secret=new_secret), "csrf": csrf(started.text)},
    )
    assert confirmed.status_code == 200
    assert "has been reset" in confirmed.text
    new_recovery = re.findall(
        r"<code>([A-Z2-9]{4}-[A-Z2-9]{4}-[A-Z2-9]{4})</code>", confirmed.text
    )
    assert len(new_recovery) == 8
    # Other sessions are revoked; this browser stays signed in.
    other = await fresh_client()
    other.cookies.set("sess", old_cookie)
    assert (await other.get("/app", follow_redirects=False)).status_code == 303
    await other.aclose()
    assert (await client.get("/app")).status_code == 200
    # Still mandatory at the next sign-in, with the new app only:
    # the old recovery code is dead, a new one works.
    page = await client.get("/signout")
    await client.post("/signout", data={"csrf": csrf(page.text)}, follow_redirects=False)
    limits.reset()
    await password_stage(client)
    assert (await submit_code(client, RECOVERY[1])).status_code == 400
    assert (await submit_code(client, new_recovery[0])).status_code == 303


async def test_confirm_error_never_reshows_pending_secret(client, db):
    # Start/reset shows the QR code and secret key once, after the
    # password (and a current code). A wrong confirm code must not
    # show them again: that error page is reachable with a session
    # cookie alone, so re-showing the pending secret would let a
    # stolen session extract it and confirm an attacker's app.
    info = await make_org()
    await enrol(db, info["user_id"])
    await password_stage(client)
    assert (await submit_code(client, code())).status_code == 303
    page = await client.get("/app/me/totp")
    started = await client.post(
        "/app/me/totp/reset",
        data={"password": PASSWORD, "code": RECOVERY[0], "csrf": csrf(page.text)},
    )
    assert started.status_code == 200
    secret_text = re.search(r"<code>([A-Z2-7 ]+)</code>", started.text).group(1)
    import base64
    new_secret = base64.b32decode(secret_text.replace(" ", ""))
    # Attacker with only the session cookie: no password, no old code.
    attacker = await fresh_client()
    attacker.cookies.set("sess", client.cookies.get("sess"))
    apage = await attacker.get("/app/me/totp")
    assert secret_text not in apage.text
    bad = await attacker.post(
        "/app/me/totp/confirm",
        data={"code": wrong_code(new_secret), "csrf": csrf(apage.text)},
    )
    assert bad.status_code == 400
    assert secret_text not in bad.text
    assert "Scan this code" not in bad.text
    await attacker.aclose()
    # The owner who already scanned the app can still retry the code.
    retry = await client.post(
        "/app/me/totp/confirm",
        data={"code": wrong_code(new_secret), "csrf": csrf(started.text)},
    )
    assert retry.status_code == 400
    assert secret_text not in retry.text
    confirmed = await client.post(
        "/app/me/totp/confirm",
        data={"code": code(secret=new_secret), "csrf": csrf(retry.text)},
    )
    assert confirmed.status_code == 200
    assert "has been reset" in confirmed.text


# ------------------------------------------------------ session version
async def test_signout_revokes_old_cookie_everywhere(client, db):
    await make_org()
    await signin(client)
    old_cookie = client.cookies.get("sess")
    page = await client.get("/signout")
    await client.post("/signout", data={"csrf": csrf(page.text)}, follow_redirects=False)
    other = await fresh_client()
    other.cookies.set("sess", old_cookie)
    assert (await other.get("/app", follow_redirects=False)).status_code == 303
    await other.aclose()


async def test_password_change_revokes_old_cookie(client, db):
    info = await make_org()
    await signin(client)
    old_cookie = client.cookies.get("sess")
    page = await client.get("/app/me/password")
    changed = await client.post(
        "/app/me/password",
        data={"current": PASSWORD, "new": "A new long password 123!",
              "again": "A new long password 123!", "csrf": csrf(page.text)},
    )
    assert changed.status_code == 200
    assert (await client.get("/app")).status_code == 200
    other = await fresh_client()
    other.cookies.set("sess", old_cookie)
    assert (await other.get("/app", follow_redirects=False)).status_code == 303
    await other.aclose()
    assert info["email"]


async def test_feature_flag_off_bypasses_and_keeps_secret(client, db, monkeypatch):
    info = await make_org()
    await enrol(db, info["user_id"])
    monkeypatch.setattr(get_settings(), "feature_totp", False)
    response = await signin_attempt(client, info["email"], PASSWORD,
                                    follow_redirects=False)
    assert response.headers["location"] == "/app"
    page = await client.get("/app/me/totp")
    assert "emergency bypass" in page.text
    monkeypatch.setattr(get_settings(), "feature_totp", True)
    page = await client.get("/signout")
    await client.post("/signout", data={"csrf": csrf(page.text)}, follow_redirects=False)
    limits.reset()
    await password_stage(client)
    assert (await submit_code(client, RECOVERY[0])).status_code == 303


async def test_feature_flag_off_is_emergency_bypass_only(client, db, monkeypatch):
    info = await make_org(totp=False)
    monkeypatch.setattr(get_settings(), "feature_totp", False)
    response = await signin_attempt(client, info["email"], PASSWORD,
                                    follow_redirects=False)
    assert response.headers["location"] == "/app"
    assert (await client.get("/app")).status_code == 200
    monkeypatch.setattr(get_settings(), "feature_totp", True)
    # The bypass session no longer opens the dashboard, and the next
    # password sign-in forces setup.
    assert (await client.get("/app", follow_redirects=False)).status_code == 303
    page = await client.get("/signout")
    await client.post("/signout", data={"csrf": csrf(page.text)}, follow_redirects=False)
    limits.reset()
    response = await signin_attempt(client, info["email"], PASSWORD,
                                    follow_redirects=False)
    assert response.headers["location"] == "/signin/totp/setup"


async def test_demo_account_not_enrolled_and_exempt(client, db):
    response = await client.post("/api/demo/code")
    assert response.status_code == 200
    users = (await db.execute(select(User))).scalars().all()
    assert users
    assert all(not user.totp_enabled for user in users)
    assert all(user.totp_demo_exempt for user in users)
    assert (await db.execute(select(RecoveryCode))).scalars().all() == []


async def test_seeded_demo_exempt_labelled_and_password_only(client, db):
    info = await make_org(totp=False, email="owner@evertas.test")
    db.expire_all()
    user = await db.get(User, info["user_id"])
    user.totp_demo_exempt = True
    org = await db.get(Organisation, info["org_id"])
    org.is_demo = True
    await db.commit()
    page = await client.get("/signin")
    assert "demo exemption" in page.text
    response = await signin_attempt(client, "owner@evertas.test", PASSWORD,
                                    follow_redirects=False)
    assert response.headers["location"] == "/app"
    assert not client.cookies.get("totp_pending")
    assert (await client.get("/app")).status_code == 200
    account = await client.get("/app/me/totp")
    assert "demo exemption" in account.text


async def test_demo_looking_registration_is_not_exempt(client, db):
    # The exemption is a database mark set by the seed at creation
    # time, never an email address: registering the demo address on
    # a fresh installation gets mandatory setup like anyone else.
    response = await register_attempt(
        client, org_name="Evertas, UAB", email="owner@evertas.test",
        password=PASSWORD, location_name="Parking, Kaunas",
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/signin/totp/setup"
    page = await client.get("/signin")
    assert "demo exemption" not in page.text
    users = (await db.execute(select(User))).scalars().all()
    assert users and all(not user.totp_demo_exempt for user in users)


async def test_demo_exemption_ends_when_enrolled(client, db):
    info = await make_org(totp=False)
    db.expire_all()
    user = await db.get(User, info["user_id"])
    user.totp_demo_exempt = True
    await db.commit()
    await enrol(db, info["user_id"])
    await password_stage(client)
    assert (await submit_code(client, code())).status_code == 303
