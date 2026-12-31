"""Kiosk screen fixes: visible errors, QR link lifetime, heartbeat.

The browser behaviour that cannot run here is pinned by static assertions on
kiosk.js; everything the server decides is exercised over HTTP.
"""

import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy import func, select

from conftest import (
    complete_totp, csrf, enrol_kiosk, first_location, issue_code, kiosk_headers,
    make_org, signin,
)
from app.db import SessionLocal
from app.models import Kiosk, PaymentRequest

ROOT = Path(__file__).resolve().parent.parent


async def _kiosk(client):
    await make_org()
    await signin(client)
    return await enrol_kiosk(client, await first_location(client))


async def _set_request(request_id, **values):
    async with SessionLocal() as session:
        row = await session.get(PaymentRequest, request_id)
        for name, value in values.items():
            setattr(row, name, value)
        await session.commit()


async def _set_kiosk(kiosk_id, **values):
    async with SessionLocal() as session:
        row = await session.get(Kiosk, kiosk_id)
        for name, value in values.items():
            setattr(row, name, value)
        await session.commit()


async def _kiosk_row(kiosk_id):
    async with SessionLocal() as session:
        return await session.get(Kiosk, kiosk_id)


# --------------------------------------------------------------------- QR svg
async def test_qr_svg_serves_a_live_code_with_no_store(client):
    kiosk_id, secret = await _kiosk(client)
    data = await issue_code(client, kiosk_id, secret)

    response = await client.get(data["qr_svg_url"])
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("image/svg+xml")
    assert "no-store" in response.headers["cache-control"]
    assert "<svg" in response.text


async def test_qr_svg_link_expires_with_the_code(client):
    kiosk_id, secret = await _kiosk(client)
    data = await issue_code(client, kiosk_id, secret)
    now = datetime.now(timezone.utc)
    await _set_request(
        data["request_id"],
        issued_at=now - timedelta(seconds=200),
        expires_at=now - timedelta(seconds=10),
    )

    response = await client.get(data["qr_svg_url"])
    assert response.status_code == 410
    assert "no-store" in response.headers["cache-control"]

    # The status poll agrees: an unscanned code past its window is expired,
    # even though no late scan has flipped the stored row yet.
    status = await client.get(
        f"/kiosk/api/codes/{data['request_id']}/status",
        headers=kiosk_headers(kiosk_id, secret),
    )
    body = status.json()
    assert body["status"] == "expired"
    assert body["remaining_seconds"] == 0
    assert body["ref"] == data["ref"]


async def test_qr_svg_is_gone_once_the_code_leaves_issued(client):
    kiosk_id, secret = await _kiosk(client)
    data = await issue_code(client, kiosk_id, secret)

    for status in ("scanned", "paying", "paid", "declined", "expired"):
        await _set_request(data["request_id"], status=status)
        response = await client.get(data["qr_svg_url"])
        assert response.status_code == 410, status
        assert "no-store" in response.headers["cache-control"], status


async def test_scanned_code_past_qr_window_is_not_reported_expired(client):
    kiosk_id, secret = await _kiosk(client)
    data = await issue_code(client, kiosk_id, secret)
    now = datetime.now(timezone.utc)
    await _set_request(
        data["request_id"], status="scanned",
        issued_at=now - timedelta(seconds=200),
        expires_at=now - timedelta(seconds=10),
    )

    status = await client.get(
        f"/kiosk/api/codes/{data['request_id']}/status",
        headers=kiosk_headers(kiosk_id, secret),
    )
    # The payment session outlives the QR window; the screen must keep
    # waiting for the payment instead of calling the code expired.
    assert status.json()["status"] == "scanned"
    assert status.json()["remaining_seconds"] == 0


# ------------------------------------------------------------------ heartbeat
async def test_disabled_kiosk_me_is_403_with_status(client):
    kiosk_id, secret = await _kiosk(client)
    old = datetime.now(timezone.utc) - timedelta(minutes=10)
    await _set_kiosk(kiosk_id, status="disabled", last_seen_at=old)

    response = await client.get("/kiosk/api/me", headers=kiosk_headers(kiosk_id, secret))
    assert response.status_code == 403
    assert response.json()["status"] == "disabled"
    assert "not active" in response.json()["error"]

    # The heartbeat still lands: the device was seen, it is just not in service.
    row = await _kiosk_row(kiosk_id)
    assert row.last_seen_at > old


async def test_inactive_kiosk_cannot_poll_status_or_cancel(client):
    kiosk_id, secret = await _kiosk(client)
    headers = kiosk_headers(kiosk_id, secret)
    data = await issue_code(client, kiosk_id, secret)

    for status in ("disabled", "revoked"):
        await _set_kiosk(kiosk_id, status=status)
        polled = await client.get(
            f"/kiosk/api/codes/{data['request_id']}/status", headers=headers
        )
        assert polled.status_code == 403
        assert polled.json()["status"] == status
        assert polled.headers["cache-control"] == "no-store"

        cancelled = await client.post(
            f"/kiosk/api/codes/{data['request_id']}/cancel",
            json={}, headers=headers,
        )
        assert cancelled.status_code == 403
        assert cancelled.json()["status"] == status

    # The old code was not quietly cancelled by a revoked credential.
    async with SessionLocal() as session:
        row = await session.get(PaymentRequest, data["request_id"])
        assert row.status == "issued" and row.cancelled_at is None


def test_kiosk_js_handles_inactive_on_poll_and_cancel():
    js = (ROOT / "app/static/kiosk.js").read_text()
    poll = js.split("function poll()")[1].split("function finish(")[0]
    assert "showDisabled()" in poll
    back = js.split("function backToAmounts()")[1].split("backBtn.addEventListener")[0]
    assert "showDisabled()" in back


async def test_me_heartbeat_updates_last_seen_throttled(client):
    kiosk_id, secret = await _kiosk(client)
    headers = kiosk_headers(kiosk_id, secret)

    await _set_kiosk(
        kiosk_id, last_seen_at=datetime.now(timezone.utc) - timedelta(minutes=10)
    )
    assert (await client.get("/kiosk/api/me", headers=headers)).status_code == 200
    seen = (await _kiosk_row(kiosk_id)).last_seen_at
    assert seen > datetime.now(timezone.utc) - timedelta(minutes=1)

    # A fresh last_seen_at is left alone: per-second polls must not each write.
    recent = (datetime.now(timezone.utc) - timedelta(seconds=5)).replace(microsecond=0)
    await _set_kiosk(kiosk_id, last_seen_at=recent)
    assert (await client.get("/kiosk/api/me", headers=headers)).status_code == 200
    assert (await _kiosk_row(kiosk_id)).last_seen_at == recent


async def test_kiosk_refused_until_organisation_two_factor_setup_is_complete(client):
    """The first kiosk exists before the owner confirms TOTP; it must wait."""
    page = await client.get("/register")
    response = await client.post(
        "/register",
        data={
            "csrf": csrf(page.text), "agree_terms": "1",
            "email": "setup-gate@example.test",
            "password": "Correct-Horse-Battery-9!", "org_name": "Setup Gate, UAB",
            "business_type": "other", "location_name": "Main location",
            "create_kiosk": "1", "kiosk_name": "Gate kiosk",
        },
        follow_redirects=False,
    )
    assert response.status_code == 200, response.text
    kiosk_id = re.search(r"Kiosk id<br><code>([A-Z0-9]{12})</code>", response.text).group(1)
    secret = re.search(r"Kiosk sign-in code<br><code>(ksk_[^<]+)</code>", response.text).group(1)
    headers = kiosk_headers(kiosk_id, secret)

    connect = await client.post(
        "/kiosk/connect", json={"kiosk_id": kiosk_id, "secret": secret}
    )
    assert connect.status_code == 403
    assert connect.json()["setup_incomplete"] is True
    assert "setup is not complete" in connect.json()["error"]
    assert "two-factor" in connect.json()["error"]

    me = await client.get("/kiosk/api/me", headers=headers)
    assert me.status_code == 403
    assert me.json()["setup_incomplete"] is True
    assert me.json()["error"] == connect.json()["error"]

    issued = await client.post(
        "/kiosk/api/codes", headers=headers,
        json={"amount_minor": 500, "currency": "EUR", "description": "Test"},
    )
    assert issued.status_code == 403
    assert issued.json()["setup_incomplete"] is True
    async with SessionLocal() as session:
        count = (
            await session.execute(select(func.count()).select_from(PaymentRequest))
        ).scalar_one()
        assert count == 0

    done = await complete_totp(client, response, "setup-gate@example.test")
    assert done.headers["location"] == "/app"
    assert (await client.get("/kiosk/api/me", headers=headers)).status_code == 200
    reconnected = await client.post(
        "/kiosk/connect", json={"kiosk_id": kiosk_id, "secret": secret}
    )
    assert reconnected.status_code == 200
    assert reconnected.json()["ok"] is True


async def test_demo_org_kiosk_still_connects_without_authenticator(client):
    """A seeded demo owner is labelled exempt, so its kiosk stays open."""
    from sqlalchemy import select, update

    from app.ids import new_id
    from app.models import Location, Organisation, User
    from app.security import keys

    info = await make_org(
        email="demo-owner@example.test", org_name="Demo Co", totp=False
    )
    secret = keys.new_kiosk_secret()
    async with SessionLocal() as session:
        await session.execute(
            update(Organisation).where(Organisation.id == info["org_id"])
            .values(is_demo=True)
        )
        await session.execute(
            update(User).where(User.id == info["user_id"])
            .values(is_demo=True, totp_demo_exempt=True)
        )
        location_id = (
            await session.execute(
                select(Location.id).where(Location.organisation_id == info["org_id"])
            )
        ).scalar_one()
        kiosk = Kiosk(
            id=new_id(), location_id=location_id, organisation_id=info["org_id"],
            name="Demo kiosk", secret_hash=keys.kiosk_secret_hash(secret),
            status="active",
        )
        session.add(kiosk)
        await session.commit()
        kiosk_id = kiosk.id

    connect = await client.post(
        "/kiosk/connect", json={"kiosk_id": kiosk_id, "secret": secret}
    )
    assert connect.status_code == 200, connect.text
    assert connect.json()["ok"] is True


async def test_kiosk_auth_rate_limit_counts_failures_only(client):
    kiosk_id, secret = await _kiosk(client)
    headers = kiosk_headers(kiosk_id, secret)

    # A working kiosk polling and refreshing must never spend the budget.
    for _ in range(35):
        assert (await client.get("/kiosk/api/me", headers=headers)).status_code == 200

    bad = kiosk_headers(kiosk_id, "wrong-secret-value")
    for _ in range(30):
        assert (await client.get("/kiosk/api/me", headers=bad)).status_code == 401
    assert (await client.get("/kiosk/api/me", headers=bad)).status_code == 429

    # And the real kiosk is not locked out by somebody else's failures.
    assert (await client.get("/kiosk/api/me", headers=headers)).status_code == 200


# ------------------------------------------------------------- screen behaviour
def test_kiosk_screen_js_error_and_reset_paths():
    js = (ROOT / "app/static/kiosk.js").read_text()
    html = (ROOT / "app/templates/kiosk/screen.html").read_text()

    # Preset/fixed failures land on the visible choice panel, never in the
    # hidden code panel and never labelled expired.
    assert 'id="choice-error"' in html
    assert 'getElementById("choice-error")' in js
    assert "showChoiceError(serverText(result.data.error)" in js
    assert 'setState("expired", result.data.error' not in js
    assert 'setState("expired", "Could not reach the server' not in js
    assert "Could not reach the server. Check the connection and try again." in js

    # Buttons lock while a code is being created, and double taps are ignored.
    assert "if (creating || outOfService) return;" in js
    assert "lockCreating(true)" in js
    assert js.count("unlockCreating()") >= 2

    # A poll failure is connection lost, not expired, and says do not pay again.
    assert "Connection lost — do not pay again" in js
    assert "pollFailed(requestId)" in js
    # Scanned/paying is decided before expiry, so it cannot flip to expired.
    assert js.index('status === "scanned"') < js.index('status === "expired"')

    # Paid resets in the 12-15s window; declined/expired at about 20s.
    assert 't("done"), 13' in js
    assert js.count('t("nextCustomer"), 20') >= 2
    assert "setTimeout(showChoices" in js

    # Reset never prefills the next customer.
    show_choices = js.split("function showChoices(options)")[1].split("function showDisabled")[0]
    assert "cents = 0;" in show_choices
    assert 'reasonEl.value = "";' in show_choices
    assert 'contextInput.value = "";' in show_choices

    # Idle heartbeat refresh and the out-of-service screen.
    assert "setInterval(refreshMe, 30000)" in js
    assert "function showDisabled()" in js
    assert "This kiosk is out of service" in js
    assert "result.status === 403" in js


async def test_scanned_or_paying_past_session_expiry_is_terminal_timeout(client):
    """Phone session timed out: the kiosk must not sit on "scanned".

    Scanned/paying with session_expires_at passed is a terminal
    session-timeout, and the poll stops handing the plate back. A live
    session past the QR window is still just scanned.
    """
    kiosk_id, secret = await _kiosk(client)
    await _set_kiosk(
        kiosk_id, context_type="parking_plate", context_label="Vehicle plate"
    )
    headers = kiosk_headers(kiosk_id, secret)
    issued = await client.post(
        "/kiosk/api/codes", headers=headers,
        json={"amount_minor": 500, "currency": "EUR",
              "description": "Vehicle plate ABC 123", "context_value": "ABC123"},
    )
    assert issued.status_code == 200, issued.text
    data = issued.json()
    now = datetime.now(timezone.utc)

    for status in ("scanned", "paying"):
        await _set_request(
            data["request_id"], status=status,
            issued_at=now - timedelta(minutes=10),
            expires_at=now - timedelta(minutes=9),
            scanned_at=now - timedelta(minutes=9),
            session_expires_at=now - timedelta(seconds=10),
        )
        response = await client.get(
            f"/kiosk/api/codes/{data['request_id']}/status", headers=headers
        )
        body = response.json()
        assert body["status"] == "session-timeout", status
        # Plate cleared: the terminal poll carries no context to redisplay.
        assert body["context_display"] is None
        assert body["context_display_value"] is None
        assert body["context_value"] is None

    # Session still live (QR window long past): still waiting on the phone.
    await _set_request(
        data["request_id"], status="scanned",
        session_expires_at=now + timedelta(minutes=2),
    )
    response = await client.get(
        f"/kiosk/api/codes/{data['request_id']}/status", headers=headers
    )
    assert response.json()["status"] == "scanned"
    assert response.json()["context_display_value"] == "ABC 123"


def test_kiosk_js_cancelled_and_timeout_clear_without_try_again():
    js = (ROOT / "app/static/kiosk.js").read_text()
    css = (ROOT / "app/static/app.css").read_text()

    # Both terminal states are decided before scanned/expired, show their
    # own words, and finish with clearContext (never tryAgain), so the
    # phone cancel cannot be undone by Try again prefill and a timed-out
    # session auto-resets instead of sticking on "Code scanned".
    for status, words in (
        ("cancelled", 't("cancelledStatus")'),
        ("session-timeout", 't("timeoutStatus")'),
    ):
        branch = js.split(f'status === "{status}"')[1].split("} else if")[0]
        assert words in branch, status
        assert "{ clearContext: true }" in branch, status
        assert "tryAgain" not in branch, status
        assert 't("nextCustomer"), 20' in branch, status  # auto-reset
        assert js.index(f'status === "{status}"') < js.index('status === "scanned"')
        assert f'.kiosk[data-state="{status}"]' in css, status

    # clearContext drops the Try-again copy and clears the plate at once;
    # finish then hides Try again and schedules the reset.
    finish = js.split("function finish(")[1].split("function abortToChoices")[0]
    assert "options.clearContext" in finish
    assert "lastIssue = null" in finish
    assert 'showCodeContext("")' in finish
    assert 'contextInput.value = ""' in finish
    assert "tryAgainBtn.hidden = !(options.tryAgain && lastIssue)" in finish
    assert "setTimeout(showChoices" in finish
