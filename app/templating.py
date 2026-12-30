"""Jinja environment and the small formatting filters the mockups use."""

import re
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from fastapi.templating import Jinja2Templates

from .security import sessions
from .services import kiosk_context, kiosks
from .settings import get_settings

TEMPLATES_DIR = Path(__file__).parent / "templates"
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))
VILNIUS = ZoneInfo("Europe/Vilnius")


def form_page(request, template: str, context: dict, *, status_code: int = 200):
    """Render a form that nobody has signed in for, with a fresh CSRF token.

    The token goes into the page and into a signed cookie, so a cross-site post
    has nothing to copy. Every render uses a new token.
    """
    settings = get_settings()
    value, cookie = sessions.issue_form(settings.session_secret)
    response = templates.TemplateResponse(
        request, template, {**context, "csrf": value}, status_code=status_code
    )
    response.set_cookie(
        sessions.FORM_COOKIE, cookie, max_age=sessions.FORM_MAX_AGE,
        httponly=True, samesite="lax", secure=settings.is_prod, path="/",
    )
    return response


def money(amount_minor: int, currency: str = "EUR") -> str:
    """€2.00 (or 2.00 USD for another currency)."""
    whole, cents = divmod(int(amount_minor), 100)
    amount = f"{whole}.{cents:02d}"
    if (currency or "EUR").upper() == "EUR":
        return f"€{amount}"
    return f"{amount} {currency}"


_AMOUNT_INPUT = re.compile(r"^\d{1,6}([.,]\d{1,2})?$")


def euro_input(value) -> str:
    """A typed amount as €2.00; empty or invalid becomes €—."""
    if value is None:
        return "€—"
    text = str(value).strip()
    if not text or not _AMOUNT_INPUT.fullmatch(text):
        return "€—"
    whole, _, cents = text.replace(",", ".").partition(".")
    minor = int(whole) * 100 + int((cents + "00")[:2])
    return f"€{minor // 100}.{minor % 100:02d}"


def kiosk_is_live(kiosk, now: datetime | None = None) -> bool:
    """True when the kiosk contacted Signum in the last 3 minutes."""
    return kiosks.is_live(kiosk, now)


def local_time(value: datetime | None) -> str:
    """29 Nov 2026, 10:44 in Vilnius time (Europe/Vilnius)."""
    if value is None:
        return "—"
    return value.astimezone(VILNIUS).strftime("%d %b %Y, %H:%M")


def local_datetime(value: datetime | None) -> str:
    """29 Nov 2026, 10:44:07 in Vilnius time (Europe/Vilnius)."""
    if value is None:
        return "—"
    return value.astimezone(VILNIUS).strftime("%d %b %Y, %H:%M:%S")


def clock(value: datetime | None) -> str:
    # 23:59:07 in Vilnius time (Europe/Vilnius), or an em dash.
    if value is None:
        return "—"
    return value.astimezone(VILNIUS).strftime("%H:%M:%S")


def display_name(value: str | None) -> str:
    """Capitalise the start of each word, keeping existing acronyms.

    "akropolis" becomes "Akropolis", "Parking, kaunas" becomes
    "Parking, Kaunas", while "Evertas, UAB" keeps its uppercase letters.
    """
    if not value:
        return ""
    out: list[str] = []
    cap_next = True
    for ch in value:
        if cap_next and ch.isalpha():
            out.append(ch.upper())
            cap_next = False
        else:
            out.append(ch)
            if ch.isspace() or ch in "-/&":
                cap_next = True
    return "".join(out)


templates.env.filters["money"] = money
templates.env.filters["euro_input"] = euro_input
templates.env.filters["local_time"] = local_time
templates.env.filters["local_datetime"] = local_datetime
templates.env.filters["clock"] = clock
templates.env.filters["display_name"] = display_name
# Kiosk context snapshot on a payment request (FR-32, FR-33): the grouped
# value (ABC 123), the labelled display, and the pay-page check wording.
templates.env.filters["context_value"] = kiosk_context.row_display_value
templates.env.filters["context_display"] = kiosk_context.row_display
templates.env.filters["context_pay_wording"] = kiosk_context.pay_wording
# One kiosk status language and shared counts for every dashboard page.
templates.env.globals["kiosk_status_key"] = kiosks.status_key
templates.env.globals["kiosk_status_label"] = kiosks.status_label
templates.env.globals["kiosk_status_badge"] = kiosks.status_badge
templates.env.globals["kiosk_status_help"] = kiosks.STATUS_HELP
templates.env.globals["kiosk_is_live"] = kiosk_is_live
