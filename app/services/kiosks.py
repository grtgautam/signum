"""Kiosk enrolment, status changes and authentication (FR-17, FR-18, SEC-04)."""

import re
from dataclasses import dataclass, field
from datetime import datetime, timezone

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from .. import access
from ..access import Ctx
from ..ids import new_id
from ..models import Kiosk, Location, Organisation
from ..security import keys
from . import audit, screen

MAX_AMOUNT_MINOR = 99_999_999
MAX_PRESETS = 6
# The built-in screen scenes that ship with the app. A scene is only a file name;
# an uploaded picture still wins over it.
SCENES = {
    "cafe": "kiosk-bg-cafe.webp",
    "parking": "kiosk-bg-parking.webp",
    "store": "kiosk-bg-store.webp",
}
SCENE_LABELS = {
    "cafe": "Coffee counter",
    "parking": "Rooftop car park",
    "store": "Small self-service shop",
}
MODES = {"fixed": "fixed", "customer": "customer"}
_AMOUNT = re.compile(r"^\d{1,6}([.,]\d{1,2})?$")


class KioskError(Exception):
    pass


@dataclass(frozen=True)
class AmountSettings:
    """What one kiosk charges, as the shop entered it (FR-25)."""

    amount_mode: str = "customer"
    fixed_amount_minor: int | None = None
    fixed_label: str | None = None
    max_amount_minor: int | None = None
    presets: list[dict] = field(default_factory=list)


def parse_amount(text: str | None, *, what: str = "amount") -> int | None:
    """"3.50" or "3,50" to 350. Empty is None; anything else is a form error."""
    raw = (text or "").strip().replace(",", ".")
    if not raw:
        return None
    if not _AMOUNT.match(raw):
        raise KioskError(f"The {what} must look like 3.50.")
    whole, _, cents = raw.partition(".")
    minor = int(whole) * 100 + int((cents + "00")[:2])
    if not 1 <= minor <= MAX_AMOUNT_MINOR:
        raise KioskError(f"The {what} must be between 0.01 and 999999.99.")
    return minor


def parse_amount_settings(
    *, amount_mode: str = "customer", fixed_amount: str | None = None,
    fixed_label: str | None = None, max_amount: str | None = None,
    preset_labels: list[str] | None = None, preset_amounts: list[str] | None = None,
) -> AmountSettings:
    mode = (amount_mode or "customer").strip().lower()
    if mode not in MODES:
        raise KioskError("Choose a fixed amount or an amount the customer picks.")

    ceiling = parse_amount(max_amount, what="maximum amount")
    fixed_minor: int | None = None
    label: str | None = None
    presets: list[dict] = []

    if mode == "fixed":
        fixed_minor = parse_amount(fixed_amount, what="fixed amount")
        if fixed_minor is None:
            raise KioskError("A fixed kiosk needs an amount.")
        label = (fixed_label or "").strip()[:80] or None
        if label is None:
            raise KioskError("A fixed kiosk needs a short service label.")
    else:
        labels = list(preset_labels or [])
        amounts = list(preset_amounts or [])
        for index in range(max(len(labels), len(amounts))):
            name = (labels[index] if index < len(labels) else "").strip()[:60]
            value = amounts[index] if index < len(amounts) else ""
            if not name and not (value or "").strip():
                continue
            if not name:
                raise KioskError(f"Preset {index + 1} needs a label.")
            preset_minor = parse_amount(value, what=f"amount of preset {index + 1}")
            if preset_minor is None:
                raise KioskError(f"Preset {index + 1} needs an amount.")
            if ceiling is not None and preset_minor > ceiling:
                raise KioskError(f"Preset {index + 1} is above the maximum amount.")
            presets.append({"label": name, "amount_minor": preset_minor})
        if len(presets) > MAX_PRESETS:
            raise KioskError(f"A kiosk can hold {MAX_PRESETS} presets.")

    return AmountSettings(
        amount_mode=mode, fixed_amount_minor=fixed_minor, fixed_label=label,
        max_amount_minor=ceiling, presets=presets,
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
    if list(kiosk.amount_presets or []) != values.presets:
        changed.append(f"presets ({len(values.presets)})")
    if not changed:
        return changed
    kiosk.amount_mode = values.amount_mode
    kiosk.fixed_amount_minor = values.fixed_amount_minor
    kiosk.fixed_label = values.fixed_label
    kiosk.max_amount_minor = values.max_amount_minor
    kiosk.amount_presets = values.presets
    return changed


def parse_scene(value: str | None) -> str | None:
    """An empty value is the default scene; anything else must be a known scene."""
    raw = (value or "").strip().lower()
    if not raw:
        return None
    if raw not in SCENES:
        raise KioskError("Choose one of the built-in screen scenes.")
    return raw


def apply_scene(kiosk: Kiosk, scene: str | None) -> list[str]:
    if kiosk.background_scene == scene:
        return []
    kiosk.background_scene = scene
    return ["screen scene"]


def scene_url(kiosk: Kiosk) -> str | None:
    """The picture the screen shows: an uploaded one first, then the scene."""
    if kiosk.background_image and kiosk.background_updated_at:
        return f"/kiosk/{kiosk.id}/background?v={int(kiosk.background_updated_at.timestamp())}"
    name = SCENES.get(kiosk.background_scene or "")
    return f"/static/img/{name}" if name else None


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


async def enrol(
    session: AsyncSession, ctx: Ctx, *, location_id: str, name: str,
    amounts: AmountSettings | None = None, background: bytes | None = None,
    scene: str | None = None,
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

    active = (
        await session.execute(
            select(func.count()).select_from(Kiosk).where(
                Kiosk.organisation_id == ctx.org_id, Kiosk.status == "active"
            )
        )
    ).scalar_one()
    if active >= ctx.organisation.tier_limit:
        raise KioskError(
            f"This organisation has reached its limit of {ctx.organisation.tier_limit} active kiosks."
        )

    secret = keys.new_kiosk_secret()
    kiosk = Kiosk(
        id=new_id(), location_id=location.id, organisation_id=ctx.org_id, name=name,
        secret_hash=keys.kiosk_secret_hash(secret), status="active",
    )
    if amounts is not None:
        apply_amount_settings(kiosk, amounts)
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
        raise KioskError("A revoked kiosk cannot be changed.")
    secret = keys.new_kiosk_secret()
    kiosk.secret_hash = keys.kiosk_secret_hash(secret)
    await audit.write(session, organisation_id=ctx.org_id, actor_user_id=ctx.user.id,
                      action="kiosk.secret_rotated", target=kiosk.name)
    await session.commit()
    return kiosk, secret


async def set_status(session: AsyncSession, ctx: Ctx, kiosk_id: str, status: str) -> Kiosk:
    if status not in {"disabled", "revoked"}:
        raise KioskError("Unknown kiosk status.")
    kiosk = await access.get_kiosk(session, ctx, kiosk_id)
    if kiosk.status == "revoked":
        raise KioskError("A revoked kiosk cannot be changed.")
    kiosk.status = status
    if status == "revoked":
        kiosk.revoked_at = datetime.now(timezone.utc)
    await audit.write(session, organisation_id=ctx.org_id, actor_user_id=ctx.user.id,
                      action=f"kiosk.{status}", target=kiosk.name)
    await session.commit()
    return kiosk


def parse_header(value: str | None) -> tuple[str, str] | None:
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

    kiosk.last_seen_at = datetime.now(timezone.utc)
    return KioskAuth(kiosk=kiosk, location=location, organisation=organisation)
