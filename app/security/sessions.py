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


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _sign(secret: str, body: str) -> str:
    return _b64(hmac.new(secret.encode(), body.encode(), hashlib.sha256).digest())


def issue(response: Response, *, user_id: str, organisation_id: str | None, csrf: str,
          secret: str, secure: bool) -> None:
    body = _b64(
        json.dumps(
            {"uid": user_id, "org": organisation_id, "csrf": csrf,
             "exp": int(time.time()) + MAX_AGE},
            separators=(",", ":"),
        ).encode()
    )
    value = f"{body}.{_sign(secret, body)}"
    response.set_cookie(
        COOKIE, value, max_age=MAX_AGE, httponly=True, samesite="lax", secure=secure, path="/"
    )


def clear(response: Response) -> None:
    response.delete_cookie(COOKIE, path="/")


def load(request: Request, secret: str) -> Session | None:
    raw = request.cookies.get(COOKIE)
    if not raw or "." not in raw:
        return None
    body, signature = raw.rsplit(".", 1)
    if not constant_time_eq(_sign(secret, body), signature):
        return None
    try:
        data = json.loads(_unb64(body))
    except (ValueError, json.JSONDecodeError):
        return None
    if int(data.get("exp", 0)) < time.time():
        return None
    return Session(
        user_id=data["uid"], organisation_id=data.get("org"), csrf=data.get("csrf", ""),
        expires_at=int(data["exp"]),
    )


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
