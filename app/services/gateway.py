"""The simulated payment gateway (FR-11, rule 12).

One adapter, idempotent by construction: the reference is derived from the
payment request id, so a retry after a crash returns the same reference and the
customer is not charged twice. Nothing here moves money.
"""

import hashlib
import hmac
from dataclasses import dataclass

from ..settings import get_settings

_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


@dataclass(frozen=True)
class ChargeResult:
    approved: bool
    reference: str
    detail: str


def reference_for(request_id: str) -> str:
    """Deterministic gateway reference: 8H2K-4M1D."""
    digest = hmac.new(b"gateway", request_id.encode(), hashlib.sha256).digest()
    chars = "".join(_ALPHABET[b % 32] for b in digest[:8])
    return f"{chars[:4]}-{chars[4:]}"


async def charge(*, request_id: str, amount_minor: int, currency: str,
                 description: str | None = None) -> ChargeResult:
    """Approve unless the merchant marked the payment as a decline test.

    The only way to get a decline in a simulated gateway is a description that
    starts with the word "decline"; docs/decisions.md records that choice.
    """
    if description and description.strip().lower().startswith("decline"):
        return ChargeResult(approved=False, reference=reference_for(request_id),
                            detail="Simulated decline")
    return ChargeResult(approved=True, reference=reference_for(request_id),
                        detail="Simulated approval")
