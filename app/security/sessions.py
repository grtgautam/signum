"""Signed cookie sessions and CSRF tokens (SEC-09)."""

import base64
import hashlib
import hmac
import json
import time
from dataclasses import dataclass

from fastapi import Request, Response

from ..ids import constant_time_eq, signed, token

COOKIE = "sess"
MAX_AGE = 8 * 3600

# A password that still needs its TOTP code (SEC-16). A different cookie
# name and a purpose inside the signed body, so this value is never a
# session: copying it into the session cookie is refused by load().
PENDING_COOKIE = "totp_pending"
PENDING_MAX_AGE = 5 * 60
# First-time setup takes longer than typing a code: scan the QR code,
# confirm, save the recovery codes. The setup stages get a longer
# pending cookie; it still grants no session by itself.
SETUP_PENDING_MAX_AGE = 15 * 60

# A form that nobody has signed in for still needs its own token: sign-in,
# registration and invitation acceptance. The token is random, held in a signed
# cookie and echoed in the form. One page render, one token.
FORM_COOKIE = "fcsrf"
FORM_MAX_AGE = 3600


class CsrfError(Exception):
    pass


@dataclass(frozen=True)
class Session:
    user_id: str
    organisation_id: str | None
    csrf: str
    expires_at: int
    # The users.session_version this cookie was issued with. Checked
    # against the database on every request (deps.current_user), which
    # is what makes sign-out and password change revoke old cookies.
    version: int = 0
    # How this session was earned: "totp" after a full password +
    # authenticator code (or first-time setup) sign-in, "password" for
    # the labelled TOTP exemptions. Trusted staff-check device enrollment
    # requires "totp".
    amr: str = "password"


@dataclass(frozen=True)
class PendingLogin:
    """Password proved, TOTP still owed. Grants nothing by itself.

    stage "code": an enrolled account owes its 6-digit or recovery
    code. Stage "setup": a real account that has not enrolled yet
    owes the whole first-time setup (QR scan and confirm). Stage
    "setup_done": setup is confirmed and the recovery codes have been
    shown; only the explicit continue step may turn this into a
    session, so the dashboard cannot be reached before the recovery
    codes are presented.
    """

    user_id: str
    organisation_id: str | None
    destination: str  # "app", "ops" or "choose"
    version: int
    expires_at: int
    stage: str = "code"  # "code", "setup" or "setup_done"
    # Where to land after sign-in (for example /staff-check when the
    # staff-check page sent the visitor to sign in). Only local paths.
    next_path: str | None = None


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _sign(secret: str, body: str) -> str:
    # HMAC-SHA256 signature for a cookie body.
    return _b64(hmac.new(secret.encode(), body.encode(), hashlib.sha256).digest())


def issue(response: Response, *, user_id: str, organisation_id: str | None, csrf: str,
          secret: str, secure: bool, version: int = 0, amr: str = "password") -> None:
    # Set the signed session cookie on the response.
    body = _b64(
        json.dumps(
            {"purpose": "session", "uid": user_id, "org": organisation_id,
             "csrf": csrf, "ver": version, "amr": amr if amr in {"totp", "password"} else "password",
             "exp": int(time.time()) + MAX_AGE},
            separators=(",", ":"),
        ).encode()
    )
    value = f"{body}.{_sign(secret, body)}"
    response.set_cookie(
        COOKIE, value, max_age=MAX_AGE, httponly=True, samesite="lax", secure=secure, path="/"
    )


def clear(response: Response) -> None:
    # Delete the session cookie.
    response.delete_cookie(COOKIE, path="/")


def _load_signed(raw: str | None, secret: str, purpose: str) -> dict | None:
    # Check a cookie's signature, purpose and expiry, then return its data.
    if not raw or "." not in raw:
        return None
    body, signature = raw.rsplit(".", 1)
    if not constant_time_eq(_sign(secret, body), signature):
        return None
    try:
        data = json.loads(_unb64(body))
    except (ValueError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict) or data.get("purpose") != purpose:
        return None
    if int(data.get("exp", 0)) < time.time():
        return None
    return data


def load(request: Request, secret: str) -> Session | None:
    # Read the session from the request cookie, or None.
    data = _load_signed(request.cookies.get(COOKIE), secret, "session")
    if data is None or not data.get("uid"):
        return None
    return Session(
        user_id=data["uid"], organisation_id=data.get("org"), csrf=data.get("csrf", ""),
        expires_at=int(data["exp"]), version=int(data.get("ver", 0)),
        amr=data.get("amr", "password") if data.get("amr") in {"totp", "password"} else "password",
    )


def issue_pending(response: Response, *, user_id: str, organisation_id: str | None,
                  destination: str, version: int, secret: str, secure: bool,
                  stage: str = "code", next_path: str | None = None) -> None:
    # Set the short-lived pending cookie for the TOTP step.
    max_age = PENDING_MAX_AGE if stage == "code" else SETUP_PENDING_MAX_AGE
    payload = {"purpose": "totp_pending", "uid": user_id, "org": organisation_id,
               "dest": destination, "ver": version, "stage": stage,
               "exp": int(time.time()) + max_age}
    if next_path:
        payload["next"] = next_path
    body = _b64(json.dumps(payload, separators=(",", ":")).encode())
    value = f"{body}.{_sign(secret, body)}"
    response.set_cookie(
        PENDING_COOKIE, value, max_age=max_age, httponly=True,
        samesite="lax", secure=secure, path="/",
    )


def load_pending(request: Request, secret: str) -> PendingLogin | None:
    # Read and validate the pending login cookie.
    data = _load_signed(request.cookies.get(PENDING_COOKIE), secret, "totp_pending")
    if data is None or not data.get("uid"):
        return None
    if data.get("dest") not in {"app", "ops", "choose"}:
        return None
    # A pending cookie issued before stages existed is a code step.
    stage = data.get("stage", "code")
    if stage not in {"code", "setup", "setup_done"}:
        return None
    next_path = data.get("next")
    if not isinstance(next_path, str) or not next_path.startswith("/") \
            or next_path.startswith("//") or "\\" in next_path:
        next_path = None
    return PendingLogin(
        user_id=data["uid"], organisation_id=data.get("org"),
        destination=data["dest"], version=int(data.get("ver", 0)),
        expires_at=int(data["exp"]), stage=stage, next_path=next_path,
    )


def clear_pending(response: Response) -> None:
    # Delete the pending login cookie.
    response.delete_cookie(PENDING_COOKIE, path="/")


def require_csrf(session: Session | None, form_token: str | None) -> None:
    """Every state-changing dashboard form carries the token from its page."""
    if session is None or not form_token or not constant_time_eq(session.csrf, form_token):
        raise CsrfError("CSRF token missing or wrong")


def issue_form(secret: str) -> tuple[str, str]:
    """Return (value for the hidden field, value for the cookie)."""
    value = token(24)
    return value, f"{value}.{signed(secret, 'form', value)}"


def check_form(secret: str, cookie_value: str | None, form_value: str | None) -> bool:
    """The cookie must be ours and must equal the field, or the post is refused."""
    if not cookie_value or not form_value or "." not in cookie_value:
        return False
    value, signature = cookie_value.rsplit(".", 1)
    if not constant_time_eq(signed(secret, "form", value), signature):
        return False
    return constant_time_eq(value, form_value)
