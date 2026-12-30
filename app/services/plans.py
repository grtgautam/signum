"""Pricing plans (FR-31): a proposal, not billing.

Signum does not handle the payment itself, so it cannot take a percentage
of each payment on top of the gateway fee. The proposed price is based on
the size of the organisation's estate: a base price that includes the
first location and first kiosk, plus a smaller amount for each extra
billable kiosk and each extra billable location. A billable kiosk is an
active kiosk at an active location of an active organisation; a billable
location is an active location of an active organisation.

All pricing constants live in this one module on purpose: the formula is
still a proposal, and adjusting it means editing the Plan values below
only. Nothing here charges anyone, nothing enforces a limit and no feature
is gated by the plan label: CSV export, kiosk branding (logo/background),
the audit log and security events work for every organisation today. The
plan stored on an organisation is a label the operator assigns; no code
limit is proposed or enforced, and no support or retention tier is
promised. The only calculation is the estimated monthly price shown on
/ops, excluding VAT, and it is a proposal only.
"""

from dataclasses import dataclass


def _euro(minor: int) -> str:
    whole, cents = divmod(int(minor), 100)
    return f"€{whole}.{cents:02d}"


@dataclass(frozen=True)
class Plan:
    key: str
    label: str
    # Minor units (cents) per month, excluding VAT, annual billing.
    # Base includes included_locations + included_kiosks; extras are
    # charged per additional billable location / kiosk.
    base_price_minor: int
    included_locations: int
    included_kiosks: int
    extra_location_minor: int
    extra_kiosk_minor: int
    # Proposed estate limits (not enforced). None means no limit.
    max_locations: int | None
    max_kiosks: int | None
    max_users: int | None
    features: tuple[str, ...]
    note: str

    @property
    def price_text(self) -> str:
        """One-line price for the /ops pricing table."""
        if self.base_price_minor == 0:
            return (
                f"{_euro(0)}, includes {self.included_locations} location and "
                f"{self.included_kiosks} kiosk"
            )
        return (
            f"{_euro(self.base_price_minor)} base including "
            f"{self.included_locations} location and "
            f"{self.included_kiosks} kiosk, then "
            f"{_euro(self.extra_kiosk_minor)} per extra kiosk and "
            f"{_euro(self.extra_location_minor)} per extra location, "
            "per month"
        )


PLANS: dict[str, Plan] = {
    "free": Plan(
        key="free",
        label="Free",
        base_price_minor=0,
        included_locations=1,
        included_kiosks=1,
        extra_location_minor=0,
        extra_kiosk_minor=0,
        max_locations=1,
        max_kiosks=1,
        max_users=3,
        features=(
            "Signed QR codes",
            "Dashboard",
            "Security events",
        ),
        note="For trying Signum at one location with one kiosk.",
    ),
    "pro": Plan(
        key="pro",
        label="Pro",
        # EUR 9 base (1 location + 1 kiosk), EUR 6 extra kiosk,
        # EUR 4 extra location, annual billing; EUR 11 base monthly.
        base_price_minor=900,
        included_locations=1,
        included_kiosks=1,
        extra_location_minor=400,
        extra_kiosk_minor=600,
        max_locations=5,
        max_kiosks=None,
        max_users=None,
        features=(
            "Everything in Free",
            "CSV export",
            "Kiosk branding: logo and background",
            "Audit log",
        ),
        note="For a cafe or small car park with a few kiosks.",
    ),
    "business": Plan(
        key="business",
        label="Business",
        # EUR 19 base (1 location + 1 kiosk), EUR 12 extra kiosk,
        # EUR 8 extra location, annual billing.
        base_price_minor=1900,
        included_locations=1,
        included_kiosks=1,
        extra_location_minor=800,
        extra_kiosk_minor=1200,
        max_locations=None,
        max_kiosks=None,
        max_users=None,
        features=(
            "Everything in Pro",
            "More locations and kiosks: extra ones priced per item",
        ),
        note="For chains and car parks with many locations and kiosks.",
    ),
}

PLAN_KEYS: tuple[str, ...] = tuple(PLANS)


def is_valid_plan(key: str) -> bool:
    # True when the key names one of the three plans.
    return key in PLANS


def get_plan(key: str) -> Plan:
    """The plan for a stored key. An unknown key reads as free, never crashes."""
    return PLANS.get(key, PLANS["free"])


def estimated_monthly_minor(
    plan_key: str, billable_kiosks: int, billable_locations: int = 1
) -> int:
    """Estimated monthly price per month, euro minor units, before VAT.

    Base price including the first location and kiosk, plus extras.
    An organisation with no billable kiosk or no billable location
    (for example suspended) estimates at zero: nothing is operating.
    Proposal only, shown on /ops and in settings: no invoice is created
    and no payment is taken.
    """
    plan = get_plan(plan_key)
    kiosks = max(0, billable_kiosks)
    locations = max(0, billable_locations)
    if plan.base_price_minor == 0 or kiosks == 0 or locations == 0:
        return 0
    return (
        plan.base_price_minor
        + max(0, kiosks - plan.included_kiosks) * plan.extra_kiosk_minor
        + max(0, locations - plan.included_locations) * plan.extra_location_minor
    )


def limit_text(value: int | None) -> str:
    # Show "Unlimited" for no limit, else the number.
    return "Unlimited" if value is None else str(value)
