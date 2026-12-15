"""Concurrency evidence for NFR-06 and FR-11.

The brief calls this file concurrent.py; that name shadows the standard library
package of the same name and breaks asyncio, so it is concurrency.py here.


Twenty simultaneous scans of one code, then two simultaneous confirmations.
Exactly one scan may succeed and exactly one transaction row may exist.

    python scripts/concurrency.py
"""

import asyncio
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import httpx  # noqa: E402
from sqlalchemy import func, select  # noqa: E402

from app.db import SessionLocal  # noqa: E402
from app.main import app  # noqa: E402
from app.models import Kiosk, Location, Organisation, Transaction, User  # noqa: E402

BASE = "http://localhost:8000"
EVIDENCE = Path(__file__).resolve().parents[2] / "thesis_assets" / "evidence" / "concurrency.md"
SCANS = 20


async def main() -> int:
    transport = httpx.ASGITransport(app=app)

    async with SessionLocal() as session:
        from app import access
        from app.services import kiosks as kiosk_service

        owner = (
            await session.execute(select(User).where(User.email == "owner@evertas.test"))
        ).scalar_one_or_none()
        if owner is None:
            print("Run scripts/seed.py first.")
            return 2
        org = (
            await session.execute(
                select(Organisation).where(Organisation.id == owner.id and False)
            )
        ).scalar_one_or_none() if False else None
        from app.models import Membership

        membership = (
            await session.execute(select(Membership).where(Membership.user_id == owner.id))
        ).scalar_one()
        ctx = await access.resolve(session, owner, membership.organisation_id)
        location = (
            await session.execute(
                select(Location).where(Location.organisation_id == ctx.org_id)
            )
        ).scalars().first()
        kiosk, secret = await kiosk_service.enrol(
            session, ctx, location_id=location.id, name=f"Concurrency {int(time.time())}"
        )

    async with httpx.AsyncClient(transport=transport, base_url=BASE) as client:
        issued = (
            await client.post(
                "/kiosk/api/codes",
                json={"amount_minor": 500, "currency": "EUR", "description": "Concurrency test"},
                headers={"Authorization": f"Kiosk {kiosk.id}:{secret}"},
            )
        ).json()

    address = issued["address"]

    async def scan() -> tuple[int, str | None]:
        async with httpx.AsyncClient(transport=transport, base_url=BASE) as c:
            response = await c.get(address, follow_redirects=False)
            return response.status_code, c.cookies.get("psess")

    results = await asyncio.gather(*[scan() for _ in range(SCANS)])
    statuses = [status for status, _cookie in results]
    accepted = statuses.count(303)
    refused = statuses.count(200)

    # the winner's session cookie is the only one that exists
    cookie = next(cookie for status, cookie in results if status == 303)

    async def confirm() -> int:
        async with httpx.AsyncClient(transport=transport, base_url=BASE) as c:
            c.cookies.set("psess", cookie, path="/p")
            response = await c.post("/pay/session/pay", follow_redirects=False)
            return response.status_code

    confirmations = await asyncio.gather(*[confirm() for _ in range(2)])

    async with SessionLocal() as session:
        rows = (
            await session.execute(
                select(func.count()).select_from(Transaction).where(
                    Transaction.payment_request_id == issued["request_id"]
                )
            )
        ).scalar_one()

    ok = accepted == 1 and refused == SCANS - 1 and confirmations.count(303) == 1 and rows == 1

    table = (
        "| Check | Expected | Measured |\n|---|---|---|\n"
        f"| Simultaneous scans of one code | 1 accepted, {SCANS - 1} refused | "
        f"{accepted} accepted, {refused} refused |\n"
        f"| Simultaneous confirmations | 1 accepted, 1 neutral | "
        f"{confirmations.count(303)} accepted, {confirmations.count(200)} neutral |\n"
        f"| Transaction rows for the request | 1 | {rows} |\n"
    )
    print(table)

    EVIDENCE.parent.mkdir(parents=True, exist_ok=True)
    EVIDENCE.write_text(
        "# Concurrency results\n\n"
        f"Run on {time.strftime('%Y-%m-%d %H:%M')} against the local instance, "
        f"{SCANS} scans issued at once.\n\n{table}\n"
        "The single accepted scan is the one whose conditional `UPDATE ... WHERE status='issued'`\n"
        "changed a row; the others changed nothing and were answered with the refusal page.\n"
    )
    print(f"written to {EVIDENCE}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
