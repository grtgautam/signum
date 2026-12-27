"""Rule-based inspection mark (FR-24, rule 14).

Over the last ten minutes, a kiosk that issued at least ten codes and had fewer
than one in five of them scanned is marked for inspection. The mark is a label.
It never blocks issuing, scanning or paying.
"""

from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import Kiosk, PaymentRequest

WINDOW_MINUTES = 10
MIN_ISSUED = 10
SCAN_RATIO = 0.2


async def marks(session: AsyncSession, organisation_id: str) -> dict[str, dict]:
    # Per kiosk: issued and scanned counts in the window, plus the inspection flag.
    since = datetime.now(timezone.utc) - timedelta(minutes=WINDOW_MINUTES)
    rows = (
        await session.execute(
            select(
                PaymentRequest.kiosk_id,
                func.count().label("issued"),
                func.count().filter(PaymentRequest.status != "issued").label("scanned"),
            )
            .where(
                PaymentRequest.organisation_id == organisation_id,
                PaymentRequest.issued_at >= since,
            )
            .group_by(PaymentRequest.kiosk_id)
        )
    ).all()

    out: dict[str, dict] = {}
    for kiosk_id, issued, scanned in rows:
        needs = issued >= MIN_ISSUED and (scanned / issued) < SCAN_RATIO
        out[kiosk_id] = {"issued": issued, "scanned": scanned, "needs_inspection": needs}
    return out


async def marked_kiosks(session: AsyncSession, organisation_id: str) -> list[Kiosk]:
    # The kiosk rows of this organisation that are marked for inspection.
    table = await marks(session, organisation_id)
    ids = [k for k, v in table.items() if v["needs_inspection"]]
    if not ids:
        return []
    return list(
        (
            await session.execute(
                select(Kiosk).where(Kiosk.organisation_id == organisation_id, Kiosk.id.in_(ids))
            )
        ).scalars()
    )
