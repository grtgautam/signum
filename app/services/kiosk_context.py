"""Kiosk context: which car, order or table a payment is for (FR-32, FR-33).

Staff configure one context per kiosk. The customer enters the value on the
kiosk *before* a code is issued, and the type, label and value are snapshotted
onto the payment request at issue time. The signed QR payload does not change:
it stays nine fields and never carries the value, so a plate is not readable
from the code itself. There is no public lookup by context value; the only
search is the organisation-scoped dashboard search.

Validation here is authoritative. The kiosk page mirrors it only to give the
customer a quick message; the server decides again on every issue.

Emergency flag: ``FEATURE_KIOSK_CONTEXT=false`` makes every kiosk report
context type ``none`` and makes issue ignore the requirement (any supplied
value is discarded). Stored kiosk settings and old payment snapshots are left
untouched, so turning the flag back on restores the configured behaviour.
"""

import re
from dataclasses import dataclass

CONTEXT_TYPES = ("none", "parking_plate", "order_number", "table", "custom")

DEFAULT_LABELS = {
    "parking_plate": "Vehicle plate",
    "order_number": "Order number",
    "table": "Table number",
}

# What the kiosk screen asks, and how the on-screen keyboard should behave.
PROMPTS = {
    "parking_plate": "Enter your vehicle plate",
    "order_number": "Enter your order number",
    "table": "Enter your table number",
}
PLACEHOLDERS = {
    "parking_plate": "ABC 123",
    "order_number": "0042",
    "table": "7",
}
INPUT_MODES = {
    "parking_plate": "text",
    "order_number": "numeric",
    "table": "numeric",
    "custom": "text",
}
MAX_LENGTHS = {
    # Raw typed length, hyphens included; the stored compact plate is at
    # most 12 characters (see _PLATE_COMPACT), so "A-B-C-1-2-3" still fits.
    "parking_plate": 23,
    "order_number": 6,
    "table": 3,
    "custom": 20,
}
PRINT_HINT = (
    "Type the short print job name or code from your print job slip, "
    "for example P-042. Up to 20 letters, numbers or hyphens."
)
CUSTOM_HINT = (
    "Type the reference from your slip or receipt, for example A-12. "
    "Up to 20 letters, numbers or hyphens."
)

_PLATE_RAW = re.compile(r"^[A-Z0-9]+(?:-[A-Z0-9]+)*$")
_PLATE_COMPACT = re.compile(r"^[A-Z0-9]{2,12}$")
_PLATE_LT = re.compile(r"^[A-Z]{3}[0-9]{3}$")
_ORDER = re.compile(r"^[0-9]{1,6}$")
_TABLE = re.compile(r"^[0-9]{1,3}$")
_CUSTOM = re.compile(r"^[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*$")


class ContextError(Exception):
    """A context value the customer must fix. The kiosk route answers 400."""


def is_print_job(context_type: str | None, context_label: str | None = None) -> bool:
    """True for a custom context whose label names a print job.

    The library registration template uses ``custom`` with the label
    "Print job code". Staff may shorten it to "Print job", so match the
    word print rather than one exact label. The stored type is still
    ``custom`` and validation is the same.
    """
    return (
        (context_type or "").lower() == "custom"
        and "print" in (context_label or "").lower()
    )


def example_value(context_type: str | None, context_label: str | None = None) -> str:
    """A short example value for placeholders and help text."""
    kind = (context_type or "").lower()
    if kind == "custom":
        return "P-042" if is_print_job(kind, context_label) else "A-12"
    return PLACEHOLDERS.get(kind, "")


def placeholder_for(context_type: str | None, context_label: str | None = None) -> str:
    """The field placeholder, marked with e.g. so it is not read as data."""
    example = example_value(context_type, context_label)
    return f"e.g. {example}" if example else ""


def help_text(context_type: str | None, context_label: str | None = None) -> str:
    """Short, type-aware help under the field on the staff check page."""
    kind = (context_type or "").lower()
    label = (
        (context_label or "").strip()
        or DEFAULT_LABELS.get(kind)
        or ("Print job code" if kind == "custom" else kind)
    )
    if kind == "parking_plate":
        return (
            "Type the exact vehicle plate, for example ABC 123. Check "
            "look-alikes: letter O is not number 0, letter I is not number 1."
        )
    if kind == "order_number":
        return (
            "Type the exact order number from the till, 1 to 6 digits, "
            "for example 0042."
        )
    if kind == "table":
        return "Type the exact table number, 1 to 3 digits, for example 7."
    if is_print_job(kind, label):
        return (
            f"Type the exact {label.lower()} from the job slip, for example "
            "P-042. Use the short print job name or code; up to 20 letters, "
            "numbers or hyphens."
        )
    return (
        f"Type the exact {label.lower()}, for example A-12. Up to 20 letters, "
        "numbers or hyphens."
    )


@dataclass(frozen=True)
class ContextSettings:
    """What one kiosk asks for, as staff configured it."""

    context_type: str = "none"
    context_label: str | None = None


@dataclass(frozen=True)
class ContextSnapshot:
    """The context frozen onto one payment request at issue time."""

    context_type: str
    context_label: str
    context_value: str

    @property
    def display_value(self) -> str:
        # Value grouped for display, e.g. ABC 123.
        return display_value(self.context_type, self.context_value)

    @property
    def display(self) -> str:
        # Label and value together, e.g. "Vehicle plate: ABC 123".
        return f"{self.context_label}: {self.display_value}"


def parse_context_settings(
    context_type: str | None = None, context_label: str | None = None
) -> ContextSettings:
    """Validate the staff form. Raises ContextError with a form-ready message.

    ``custom`` needs its own label. The known types use the label staff typed
    or fall back to the default label, which is then stored, so the kiosk row
    and every snapshot say exactly what the customer was asked.
    """
    # A forged multipart form can send a file where text belongs; that is a
    # form error, never a crash.
    if context_type is not None and not isinstance(context_type, str):
        raise ContextError("Choose what the customer enters from the list.")
    if context_label is not None and not isinstance(context_label, str):
        raise ContextError("The context label must be text.")
    kind = (context_type or "none").replace("\x00", "").strip().lower() or "none"
    if kind not in CONTEXT_TYPES:
        raise ContextError(
            "Choose what the customer enters: nothing, a vehicle plate, "
            "an order number, a table number or a custom reference."
        )
    # NUL bytes cannot be stored in Postgres text; drop them, do not 500.
    label = " ".join((context_label or "").replace("\x00", "").split()) or None
    if label is not None and len(label) > 40:
        raise ContextError("The context label must be at most 40 characters.")
    if kind == "none":
        return ContextSettings(context_type="none", context_label=None)
    if kind == "custom" and label is None:
        raise ContextError("A custom context needs a label, for example “Locker number”.")
    return ContextSettings(
        context_type=kind, context_label=label or DEFAULT_LABELS[kind]
    )


def _describe(context_type: str | None, context_label: str | None) -> str:
    # Short text for audit logs, e.g. "parking_plate (Vehicle plate)".
    kind = context_type or "none"
    if kind == "none":
        return "none"
    return f"{kind} ({context_label})" if context_label else kind


def apply_context_settings(kiosk, values: ContextSettings) -> list[str]:
    """Write the values onto the kiosk row; return the names that changed.

    The change string names the old and the new setting, so the audit log
    shows what staff actually switched from and to.
    """
    old = (kiosk.context_type, kiosk.context_label)
    if old == (values.context_type, values.context_label):
        return []
    kiosk.context_type = values.context_type
    kiosk.context_label = values.context_label
    return [
        f"context {_describe(*old)} -> "
        f"{_describe(values.context_type, values.context_label)}"
    ]


def effective_type(kiosk, *, enabled: bool = True) -> str:
    """The type customers see. The emergency flag reports ``none``."""
    if not enabled:
        return "none"
    kind = getattr(kiosk, "context_type", None) or "none"
    return kind if kind in CONTEXT_TYPES else "none"


def config_for_kiosk(kiosk, *, enabled: bool = True) -> dict:
    """The context part of ``GET /kiosk/api/me``."""
    kind = effective_type(kiosk, enabled=enabled)
    if kind == "none":
        return {
            "context_type": "none",
            "context_label": None,
            "context_required": False,
            "context_prompt": None,
            "context_placeholder": None,
            "context_input_mode": None,
            "context_max_length": None,
        }
    label = getattr(kiosk, "context_label", None) or DEFAULT_LABELS.get(kind) or kind
    if is_print_job(kind, label):
        prompt = "Enter the short print job name or code"
    elif kind == "custom":
        prompt = f"Enter your {label.lower()}"
    else:
        prompt = PROMPTS[kind]
    if kind == "custom":
        placeholder = placeholder_for(kind, label)
    else:
        placeholder = PLACEHOLDERS[kind]
    return {
        "context_type": kind,
        "context_label": label,
        "context_required": True,
        "context_prompt": prompt,
        "context_placeholder": placeholder,
        "context_help": help_text(kind, label),
        "context_input_mode": INPUT_MODES[kind],
        "context_max_length": MAX_LENGTHS[kind],
    }


def _required_message(kind: str, label: str) -> str:
    # The "enter ... first" message for a missing context value.
    if kind == "parking_plate":
        return "Enter your vehicle plate first."
    if kind == "order_number":
        return "Enter your order number first."
    if kind == "table":
        return "Enter your table number first."
    return f"Enter your {label.lower()} first."


def validate_value(
    context_type: str | None,
    context_label: str | None,
    raw,
    *,
    enabled: bool = True,
) -> ContextSnapshot | None:
    """Normalise one customer-entered value, or raise ContextError.

    Returns ``None`` when no context is configured (or the flag is off): a
    supplied value is discarded, never stored. Plates are stored compact
    (``ABC123``) and grouped only for display (``ABC 123``). Order and table
    numbers keep their leading zeros, exactly as entered.
    """
    kind = (
        context_type.replace("\x00", "").strip().lower()
        if isinstance(context_type, str) else "none"
    )
    if not enabled or kind in ("", "none"):
        return None
    if kind not in CONTEXT_TYPES:
        raise ContextError("This kiosk is not set up correctly. It cannot take payments.")
    label = (
        context_label.replace("\x00", "")
        if isinstance(context_label, str) and context_label
        else DEFAULT_LABELS.get(kind) or kind
    )

    if raw is None or (isinstance(raw, str) and not raw.strip()):
        raise ContextError(_required_message(kind, label))
    if not isinstance(raw, str) or len(raw) > 64:
        raise ContextError(f"That {label.lower()} does not look right. Check it and try again.")
    text = raw.strip()

    if kind == "parking_plate":
        # Loose enough for foreign plates, safe enough for a database column
        # and a CSV cell: letters, digits and single hyphens only.
        spaced = re.sub(r"\s+", "", text).upper()
        compact = spaced.replace("-", "")
        if not _PLATE_RAW.match(spaced) or not _PLATE_COMPACT.match(compact):
            raise ContextError(
                "Enter the plate with letters and numbers only, for example ABC 123."
            )
        value = compact
    elif kind == "order_number":
        if not _ORDER.match(text):
            raise ContextError("The order number is 1 to 6 digits, for example 0042.")
        value = text
    elif kind == "table":
        if not _TABLE.match(text):
            raise ContextError("The table number is 1 to 3 digits, for example 7.")
        value = text
    else:  # custom
        if len(text) > 20 or not _CUSTOM.match(text):
            example = example_value(kind, label)
            raise ContextError(
                f"The {label.lower()} is up to 20 letters, numbers or hyphens, "
                f"for example {example}."
            )
        value = text

    return ContextSnapshot(context_type=kind, context_label=label, context_value=value)


def snapshot_for_kiosk(kiosk, raw, *, enabled: bool = True) -> ContextSnapshot | None:
    # Validate a raw value against one kiosk's stored context settings.
    return validate_value(
        getattr(kiosk, "context_type", None),
        getattr(kiosk, "context_label", None),
        raw,
        enabled=enabled,
    )


def display_value(context_type: str | None, value: str | None) -> str:
    """The stored value as a person reads it: ABC123 becomes ABC 123."""
    if not value:
        return ""
    if context_type == "parking_plate" and _PLATE_LT.match(value):
        return f"{value[:3]} {value[3:]}"
    return value


def _parts(row) -> tuple[str | None, str | None, str | None]:
    # Read type, label and value from a payment row, or three Nones.
    if row is None:
        return None, None, None
    return (
        getattr(row, "context_type", None),
        getattr(row, "context_label", None),
        getattr(row, "context_value", None),
    )


def row_display_value(row) -> str:
    # Display form of a payment's context value, or an empty string.
    kind, _label, value = _parts(row)
    return display_value(kind, value)


def row_display(row) -> str | None:
    """“Vehicle plate: ABC 123”, or None when the payment has no context."""
    kind, label, value = _parts(row)
    if not kind or not value:
        return None
    return f"{label or DEFAULT_LABELS.get(kind) or kind}: {display_value(kind, value)}"


def pay_wording(row) -> str | None:
    """The check-this-is-yours line on the pay page.

    The value is customer-entered and unverified (there is no camera or till
    integration), so the wording asks the payer to check it before paying.
    """
    kind, label, value = _parts(row)
    if not kind or not value:
        return None
    shown = display_value(kind, value)
    if kind == "parking_plate":
        return f"Paying for plate {shown} — check this is your car before you pay."
    if kind == "order_number":
        return f"Paying for order {shown} — check this is your order before you pay."
    if kind == "table":
        return f"Paying for table {shown} — check this is your table before you pay."
    return f"Paying for {label or 'reference'} {shown} — check this is correct before you pay."


def search_candidates(query: str) -> list[str]:
    """Stored values a dashboard search should match, upper-cased.

    “abc 123”, “ABC-123” and “ABC123” all find the plate stored as ABC123.
    “42” also finds the order stored as 0042. Matching is exact after this
    normalisation, never a partial-plate browse.
    """
    text = (query or "").replace("\x00", "").strip() if isinstance(query, str) else ""
    if not text:
        return []
    candidates = {text.upper(), re.sub(r"[\s-]+", "", text).upper()}
    compact = re.sub(r"[\s-]+", "", text)
    if compact.isdigit():
        candidates.add(compact.lstrip("0") or "0")
        # Staff may type the padded form of a short stored number, or the
        # short form of a padded one; cover the widths the kiosk accepts.
        for width in (2, 3, 4, 5, 6):
            candidates.add((compact.lstrip("0") or "0").zfill(width))
    return sorted(candidates)
