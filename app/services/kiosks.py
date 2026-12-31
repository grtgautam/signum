"""Kiosk enrolment, status changes and authentication (FR-17, FR-18, SEC-04)."""

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from .. import access
from ..access import Ctx
from ..ids import new_id
from ..models import Kiosk, Location, Organisation
from ..security import keys
from . import audit, kiosk_context, screen

MAX_AMOUNT_MINOR = 99_999_999
# When a kiosk has no explicit ceiling, typed custom amounts stop at
# 1000.00 EUR. That is low enough that keypad mashing cannot make an
# absurd payment code, while still covering normal counter prices.
DEFAULT_MAX_AMOUNT_MINOR = 100_000
MAX_PRESETS = 6
LIVE_AFTER = timedelta(minutes=3)
STALE_AFTER = timedelta(days=7)
STATUS_LABELS = {
    "active": "Active",
    "stale": "Not seen 7+ days",
    "not_connected": "Not connected yet",
    "disabled": "Paused",
    "revoked": "Disconnected",
}
STATUS_HELP = (
    "Seen now = contact in the last 3 minutes. "
    "Active = contact in the last 7 days. "
    "Not seen 7+ days = no contact for 7 days or more. "
    "Not connected yet = never connected."
)
STATUS_BADGES = {
    "active": "badge-ok",
    "stale": "badge-warn",
    "not_connected": "badge-muted",
    "disabled": "badge-muted",
    "revoked": "badge-muted",
}
MAX_PRESET_DURATION_MINUTES = 43200  # 30 days
# The built-in screen scenes that ship with the app. A scene is only a file name;
# an uploaded picture still wins over it.
SCENES = {
    "cafe": "kiosk-bg-cafe.webp",
    "parking": "kiosk-bg-parking.webp",
    "library": "kiosk-bg-library.webp",
}
SCENE_LABELS = {
    "cafe": "Cafe",
    "parking": "Parking",
    "library": "Library",
}
MODES = {"fixed": "fixed", "customer": "customer"}
_AMOUNT = re.compile(r"^\d{1,6}([.,]\d{1,2})?$")


class KioskError(Exception):
    pass


def effective_max_amount_minor(kiosk) -> int:
    """The ceiling the kiosk screen and server enforce for typed amounts."""
    if kiosk is not None and kiosk.max_amount_minor is not None:
        return int(kiosk.max_amount_minor)
    return DEFAULT_MAX_AMOUNT_MINOR


def status_key(kiosk, now: datetime | None = None) -> str:
    """One status language for every dashboard page.

    Stale means an active kiosk has not contacted Signum for 7 days or
    more. A kiosk that never connected is not connected yet, not stale.
    """
    if kiosk.status != "active":
        return kiosk.status
    if kiosk.last_seen_at is None:
        return "not_connected"
    if now is None:
        now = datetime.now(timezone.utc)
    seen = kiosk.last_seen_at
    if now.tzinfo is None and seen.tzinfo is not None:
        now = now.replace(tzinfo=timezone.utc)
    elif now.tzinfo is not None and seen.tzinfo is None:
        seen = seen.replace(tzinfo=timezone.utc)
    if now - seen >= STALE_AFTER:
        return "stale"
    return "active"


def is_live(kiosk, now: datetime | None = None) -> bool:
    """True when an active kiosk contacted Signum in the last 3 minutes."""
    if kiosk.status != "active" or kiosk.last_seen_at is None:
        return False
    if now is None:
        now = datetime.now(timezone.utc)
    seen = kiosk.last_seen_at
    if now.tzinfo is None and seen.tzinfo is not None:
        now = now.replace(tzinfo=timezone.utc)
    elif now.tzinfo is not None and seen.tzinfo is None:
        seen = seen.replace(tzinfo=timezone.utc)
    return timedelta(0) <= now - seen <= LIVE_AFTER


def status_label(kiosk, now: datetime | None = None) -> str:
    if is_live(kiosk, now):
        return "Seen now"
    return STATUS_LABELS.get(status_key(kiosk, now), kiosk.status.capitalize())


def status_badge(kiosk, now: datetime | None = None) -> str:
    if is_live(kiosk, now):
        return "badge-ok"
    return STATUS_BADGES.get(status_key(kiosk, now), "badge-muted")


def health_counts(kiosk_rows, marked, now: datetime | None = None) -> dict:
    """Shared counts across Overview, Kiosks and Organisation settings.

    ``attention`` is the number of kiosks that need attention: stale, not
    connected yet, or marked for inspection (each kiosk counted once).
    ``live_now`` is the number of active kiosks seen in the last 3 minutes.
    """
    if now is None:
        now = datetime.now(timezone.utc)
    counts = {"active": 0, "stale": 0, "not_connected": 0, "disabled": 0,
              "revoked": 0, "live_now": 0}
    attention_ids = set()
    for kiosk in kiosk_rows:
        key = status_key(kiosk, now)
        counts[key] = counts.get(key, 0) + 1
        if is_live(kiosk, now):
            counts["live_now"] += 1
        if key in {"stale", "not_connected"}:
            attention_ids.add(kiosk.id)
    marked_ids = {k.id for k in marked}
    attention_ids |= marked_ids
    counts["marked"] = len(marked_ids)
    counts["attention"] = len(attention_ids)
    counts["total"] = len(kiosk_rows)
    return counts


@dataclass(frozen=True)
class AmountSettings:
    """What one kiosk charges, as the shop entered it (FR-25)."""

    amount_mode: str = "customer"
    fixed_amount_minor: int | None = None
    fixed_label: str | None = None
    max_amount_minor: int | None = None
    allow_custom_amount: bool = True
    presets: list[dict] = field(default_factory=list)


def _form_text(value, what: str) -> str:
    """Form text, or a form error when a forged post sends a file instead."""
    if value is None:
        return ""
    if not isinstance(value, str):
        raise KioskError(f"The {what} must be text.")
    return value.replace("\x00", "")


def parse_amount(text: str | None, *, what: str = "amount") -> int | None:
    """"3.50" or "3,50" to 350. Empty is None; anything else is a form error."""
    raw = _form_text(text, what).strip().replace(",", ".")
    if not raw:
        return None
    if not _AMOUNT.match(raw):
        if re.fullmatch(r"\d+[.,]\d{3,}", raw):
            raise KioskError(
                f"The {what} must have at most 2 decimal places, for example 3.50."
            )
        if re.fullmatch(r"\d+([.,]\d+)?", raw):
            raise KioskError(f"The {what} must be between 0.01 and 999999.99.")
        raise KioskError(f"The {what} must look like 3.50.")
    whole, _, cents = raw.partition(".")
    minor = int(whole) * 100 + int((cents + "00")[:2])
    if not 1 <= minor <= MAX_AMOUNT_MINOR:
        raise KioskError(f"The {what} must be between 0.01 and 999999.99.")
    return minor


def parse_preset_duration(value, *, index: int) -> int | None:
    """Optional price-button validity in whole minutes, 1 to 43200.

    Empty means the button carries no cover time at all (and no
    ``duration_minutes`` key is stored). Anything that is not a plain
    whole number in range is a form error, never silently dropped:
    a mistyped duration would otherwise turn a timed parking tariff
    into an untimed payment staff cannot check.
    """
    message = (
        f"How long price button {index + 1} covers the payment must be "
        f"whole minutes, 1 to {MAX_PRESET_DURATION_MINUTES}, or empty."
    )
    if value is None:
        return None
    if isinstance(value, bool):
        raise KioskError(message)
    if isinstance(value, int):
        minutes = value
    else:
        raw = _form_text(value, "price button cover time").strip()
        if not raw:
            return None
        if not re.fullmatch(r"[0-9]+", raw):
            raise KioskError(message)
        minutes = int(raw)
    if not 1 <= minutes <= MAX_PRESET_DURATION_MINUTES:
        raise KioskError(message)
    return minutes


def parse_amount_settings(
    *, amount_mode: str = "customer", fixed_amount: str | None = None,
    fixed_label: str | None = None, max_amount: str | None = None,
    allow_custom_amount: bool | str | None = True,
    preset_labels: list[str] | None = None, preset_amounts: list[str] | None = None,
    preset_durations: list | None = None,
) -> AmountSettings:
    # Validate the amount and price-button form and return clean settings.
    mode = (_form_text(amount_mode, "amount mode") or "customer").strip().lower()
    if mode not in MODES:
        raise KioskError("Choose a fixed amount or an amount the customer picks.")
    if isinstance(allow_custom_amount, str):
        allow_custom = allow_custom_amount.strip().lower() in {
            "1", "true", "on", "yes",
        }
    else:
        allow_custom = True if allow_custom_amount is None else bool(allow_custom_amount)

    ceiling = parse_amount(max_amount, what="maximum amount")
    fixed_minor: int | None = None
    label: str | None = None
    presets: list[dict] = []

    if mode == "fixed":
        fixed_minor = parse_amount(fixed_amount, what="fixed amount")
        if fixed_minor is None:
            raise KioskError("A fixed kiosk needs an amount.")
        label = _form_text(fixed_label, "service label").strip()[:80] or None
        if label is None:
            raise KioskError("A fixed kiosk needs a short service label.")
    else:
        labels = list(preset_labels or [])
        amounts = list(preset_amounts or [])
        durations = list(preset_durations or [])
        seen_labels: dict[str, int] = {}
        for index in range(max(len(labels), len(amounts), len(durations))):
            name = _form_text(
                labels[index] if index < len(labels) else "", "price button text"
            ).strip()[:60]
            value = amounts[index] if index < len(amounts) else ""
            duration = parse_preset_duration(
                durations[index] if index < len(durations) else None, index=index
            )
            if not name and not _form_text(value, f"amount for price button {index + 1}").strip() \
                    and duration is None:
                continue
            if not name:
                raise KioskError(f"Enter text for price button {index + 1}.")
            preset_minor = parse_amount(value, what=f"price for price button {index + 1}")
            if preset_minor is None:
                raise KioskError(f"Enter a price for price button {index + 1}.")
            if ceiling is not None and preset_minor > ceiling:
                raise KioskError(f"The price for price button {index + 1} is above the maximum amount.")
            # Texts identify the price buttons on the kiosk screen, so two
            # buttons with the same words (whatever their price) would be
            # ambiguous. Refuse duplicate text outright.
            name_key = name.casefold()
            if name_key in seen_labels:
                raise KioskError(
                    f"Price button {index + 1} has the same text as price button "
                    f"{seen_labels[name_key]}. Use different text for each price button."
                )
            seen_labels[name_key] = index + 1
            preset = {"label": name, "amount_minor": preset_minor}
            if duration is not None:
                preset["duration_minutes"] = duration
            presets.append(preset)
        if len(presets) > MAX_PRESETS:
            raise KioskError(f"A kiosk can hold {MAX_PRESETS} price buttons.")
        if not allow_custom and not presets:
            raise KioskError(
                "Add at least one price button, or let the customer type their own amount."
            )

    return AmountSettings(
        amount_mode=mode, fixed_amount_minor=fixed_minor, fixed_label=label,
        max_amount_minor=ceiling, allow_custom_amount=allow_custom, presets=presets,
    )


def apply_amount_settings(kiosk: Kiosk, values: AmountSettings) -> list[str]:
    """Write the values onto the row and return the names that changed."""
    changed: list[str] = []
    if kiosk.amount_mode != values.amount_mode:
        changed.append("amount mode")
    if (kiosk.fixed_amount_minor, kiosk.fixed_label or None) != (
        values.fixed_amount_minor, values.fixed_label
    ):
        changed.append("fixed amount" if values.amount_mode == "fixed" else "fixed amount (cleared)")
    if kiosk.max_amount_minor != values.max_amount_minor:
        changed.append("customer maximum")
    current_allow = True if kiosk.allow_custom_amount is None else bool(kiosk.allow_custom_amount)
    if current_allow != values.allow_custom_amount:
        changed.append("typed custom amount")
    if list(kiosk.amount_presets or []) != values.presets:
        changed.append(f"price buttons ({len(values.presets)})")
    if not changed:
        return changed
    kiosk.amount_mode = values.amount_mode
    kiosk.fixed_amount_minor = values.fixed_amount_minor
    kiosk.fixed_label = values.fixed_label
    kiosk.max_amount_minor = values.max_amount_minor
    kiosk.allow_custom_amount = values.allow_custom_amount
    kiosk.amount_presets = values.presets
    return changed


def parse_scene(value: str | None) -> str | None:
    """An empty value is the default scene; anything else must be a known scene."""
    raw = _form_text(value, "screen scene").strip().lower()
    if not raw:
        return None
    if raw not in SCENES:
        raise KioskError("Choose one of the built-in screen scenes.")
    return raw


def apply_scene(kiosk: Kiosk, scene: str | None) -> list[str]:
    # Set the background scene and report it when it changed.
    if kiosk.background_scene == scene:
        return []
    kiosk.background_scene = scene
    return ["screen scene"]


def scene_url(kiosk: Kiosk) -> str | None:
    """The picture the screen shows: an uploaded one first, then the scene."""
    if kiosk.background_image and kiosk.background_updated_at:
        return f"/kiosk/{kiosk.id}/background?v={int(kiosk.background_updated_at.timestamp())}"
    name = SCENES.get(kiosk.background_scene or "")
    return f"/static/img/{name}?v=2" if name else None


def set_background(kiosk: Kiosk, blob: bytes, mime: str) -> None:
    """Store picture bytes that `screen.prepare` already made small."""
    kiosk.background_image = blob
    kiosk.background_mime = mime
    kiosk.background_updated_at = datetime.now(timezone.utc)


def store_background(kiosk: Kiosk, raw: bytes) -> None:
    """Decode, downscale and store the picture in the row."""
    try:
        blob, mime = screen.prepare(raw)
    except screen.ImageError as exc:
        raise KioskError(str(exc)) from exc
    set_background(kiosk, blob, mime)


def clear_background(kiosk: Kiosk) -> bool:
    # Remove the uploaded picture; return True when one was removed.
    if kiosk.background_image is None:
        return False
    kiosk.background_image = None
    kiosk.background_mime = None
    kiosk.background_updated_at = None
    return True


@dataclass(frozen=True)
class KioskAuth:
    kiosk: Kiosk
    location: Location
    organisation: Organisation
    # True when authenticate() moved last_seen_at and the caller must commit
    # for the heartbeat to survive the request.
    seen_updated: bool = False


async def enrol(
    session: AsyncSession, ctx: Ctx, *, location_id: str, name: str,
    amounts: AmountSettings | None = None, background: bytes | None = None,
    scene: str | None = None,
    context: kiosk_context.ContextSettings | None = None,
) -> tuple[Kiosk, str]:
    # The column holds 120 characters. Refuse a long name here so a forged form
    # post is a form error and never a database error.
    name = name.strip()
    if not 1 <= len(name) <= 120:
        raise KioskError("The kiosk name must be 1 to 120 characters.")
    location = await access.get_location(session, ctx, location_id)

    # (location_id, name) is unique in the table; answer with a form error.
    clash = (
        await session.execute(
            select(func.count()).select_from(Kiosk).where(
                Kiosk.location_id == location.id, Kiosk.name == name
            )
        )
    ).scalar_one()
    if clash:
        raise KioskError("A kiosk with this name already exists at this location.")

    secret = keys.new_kiosk_secret()
    kiosk = Kiosk(
        id=new_id(), location_id=location.id, organisation_id=ctx.org_id, name=name,
        secret_hash=keys.kiosk_secret_hash(secret), status="active",
    )
    if amounts is not None:
        apply_amount_settings(kiosk, amounts)
    if context is not None:
        kiosk_context.apply_context_settings(kiosk, context)
    if scene:
        apply_scene(kiosk, scene)
    if background:
        store_background(kiosk, background)
    session.add(kiosk)
    await audit.write(session, organisation_id=ctx.org_id, actor_user_id=ctx.user.id,
                      action="kiosk.enrolled", target=f"{location.name} / {kiosk.name}")
    await session.commit()
    return kiosk, secret


async def rotate_secret(session: AsyncSession, ctx: Ctx, kiosk_id: str) -> tuple[Kiosk, str]:
    """Replace the secret of one kiosk. The old secret stops matching at once.

    The kiosk id, its name, its location and its history stay the same; only the
    hash in the row changes, so nothing has to be enrolled again.
    """
    kiosk = await access.get_kiosk(session, ctx, kiosk_id)
    if kiosk.status == "revoked":
        raise KioskError("A disconnected kiosk cannot be changed.")
    secret = keys.new_kiosk_secret()
    kiosk.secret_hash = keys.kiosk_secret_hash(secret)
    await audit.write(session, organisation_id=ctx.org_id, actor_user_id=ctx.user.id,
                      action="kiosk.secret_rotated", target=kiosk.name)
    await session.commit()
    return kiosk, secret


async def set_status(session: AsyncSession, ctx: Ctx, kiosk_id: str, status: str) -> Kiosk:
    """Move a kiosk between active, disabled and revoked.

    Disabling is reversible: a disabled kiosk can be enabled again and keeps
    its secret, settings and history. Revoking is final. A move to the status
    the kiosk already has is refused, so it writes no second audit row.
    """
    if status not in {"active", "disabled", "revoked"}:
        raise KioskError("Unknown kiosk status.")
    kiosk = await access.get_kiosk(session, ctx, kiosk_id)
    if kiosk.status == "revoked":
        raise KioskError("A disconnected kiosk cannot be changed.")
    if kiosk.status == status:
        raise KioskError(f"This kiosk is already {status}.")
    kiosk.status = status
    if status == "revoked":
        kiosk.revoked_at = datetime.now(timezone.utc)
    action = "kiosk.enabled" if status == "active" else f"kiosk.{status}"
    await audit.write(session, organisation_id=ctx.org_id, actor_user_id=ctx.user.id,
                      action=action, target=kiosk.name)
    await session.commit()
    return kiosk


def parse_header(value: str | None) -> tuple[str, str] | None:
    # Split an "Authorization: Kiosk id:secret" header, or return None.
    if not value or not value.startswith("Kiosk "):
        return None
    rest = value[len("Kiosk "):].strip()
    if ":" not in rest:
        return None
    kiosk_id, secret = rest.split(":", 1)
    if not kiosk_id or not secret:
        return None
    return kiosk_id, secret


async def authenticate(session: AsyncSession, header: str | None) -> KioskAuth | None:
    """Kiosk credentials, never a cookie. Same answer for unknown id and bad secret."""
    parsed = parse_header(header)
    if parsed is None:
        return None
    kiosk_id, secret = parsed

    kiosk = (await session.execute(select(Kiosk).where(Kiosk.id == kiosk_id))).scalar_one_or_none()
    matched = keys.kiosk_secret_matches(secret, kiosk.secret_hash if kiosk else None)
    if kiosk is None or not matched:
        return None

    location = await session.get(Location, kiosk.location_id)
    organisation = await session.get(Organisation, kiosk.organisation_id)
    if location is None or organisation is None:
        return None

    # Heartbeat, throttled: the screen polls a code every second and refreshes
    # itself about every 30 seconds when idle, but last_seen_at only needs to
    # move often enough for the dashboard to tell a live kiosk from a stale
    # one. Twenty seconds keeps every idle refresh a write and the per-second
    # polls read-only.
    now = datetime.now(timezone.utc)
    seen = kiosk.last_seen_at
    if seen is not None and seen.tzinfo is None:
        seen = seen.replace(tzinfo=timezone.utc)
    seen_updated = seen is None or now - seen >= timedelta(seconds=20)
    if seen_updated:
        kiosk.last_seen_at = now
    return KioskAuth(
        kiosk=kiosk, location=location, organisation=organisation,
        seen_updated=seen_updated,
    )
