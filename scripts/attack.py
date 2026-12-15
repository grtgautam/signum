"""The four attacks from section 13 of the build brief.

Runs against the application through its HTTP interface, prints a table and
writes ../thesis_assets/evidence/attack.md. Exits non-zero if any expectation fails.

    python scripts/attack.py
"""

import asyncio
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import httpx  # noqa: E402

from app.main import app  # noqa: E402
from app.security import payload as payload_mod  # noqa: E402

BASE = "http://localhost:8000"
EVIDENCE = Path(__file__).resolve().parents[2] / "thesis_assets" / "evidence" / "attack.md"


async def issue(client: httpx.AsyncClient, kiosk_id: str, secret: str, amount: int = 500):
    response = await client.post(
        "/kiosk/api/codes",
        json={"amount_minor": amount, "currency": "EUR", "description": "Attack test"},
        headers={"Authorization": f"Kiosk {kiosk_id}:{secret}"},
    )
    response.raise_for_status()
    return response.json()


async def main() -> int:
    transport = httpx.ASGITransport(app=app)
    rows: list[tuple[str, str, str, bool]] = []

    async with httpx.AsyncClient(transport=transport, base_url=BASE) as client:
        # the seeded kiosk 1 of Evertas, read from the database
        from sqlalchemy import select

        from app.db import SessionLocal
        from app.models import Kiosk, Location, Organisation

        async with SessionLocal() as session:
            kiosk = (
                await session.execute(select(Kiosk).where(Kiosk.name == "Kiosk 1"))
            ).scalars().first()
            location = await session.get(Location, kiosk.location_id)
            organisation = await session.get(Organisation, kiosk.organisation_id)
        if kiosk is None:
            print("Run scripts/seed.py first.")
            return 2

        # the secret is not stored, so the script creates a fresh kiosk of its own
        from app import access
        from app.services import kiosks as kiosk_service

        async with SessionLocal() as session:
            from app.models import User

            owner = (
                await session.execute(select(User).where(User.email == "owner@evertas.test"))
            ).scalar_one()
            ctx = await access.resolve(session, owner, organisation.id)
            kiosk, secret = await kiosk_service.enrol(
                session, ctx, location_id=location.id, name=f"Attack {int(time.time())}"
            )

        # 1. substituted: a well-formed address with a signature that is not ours
        genuine = await issue(client, kiosk.id, secret)
        token = genuine["address"].split("/pay/", 1)[1]
        payload_b64, signature_b64 = token.rsplit(".", 1)
        fake_signature = payload_mod.b64e(b"\x00" * 64)
        response = await client.get(
            f"/pay/{payload_b64}.{fake_signature}", follow_redirects=False
        )
        rows.append(("substituted", "random 64-byte signature", "bad-signature",
                     response.headers.get("X-Refusal-Reason") == "bad-signature"))

        # 2. altered: one byte of the amount changed, the signature kept
        changed = payload_mod.b64d(payload_b64).replace(b"|500|", b"|900|")
        response = await client.get(
            f"/pay/{payload_mod.b64e(changed)}.{signature_b64}", follow_redirects=False
        )
        rows.append(("altered", "amount 500 -> 900", "bad-signature",
                     response.headers.get("X-Refusal-Reason") == "bad-signature"))

        # 3. replayed: a genuine code used twice
        first = await client.get(genuine["address"], follow_redirects=False)
        second = await client.get(genuine["address"], follow_redirects=False)
        rows.append(("replayed", "same code scanned twice", "used",
                     first.status_code == 303
                     and second.headers.get("X-Refusal-Reason") == "used"))

        # 4. expired: a code issued with a one second lifetime
        os.environ["QR_TTL_SECONDS"] = "1"
        from app.settings import get_settings

        get_settings.cache_clear()
        short = await issue(client, kiosk.id, secret)
        time.sleep(2.1)
        response = await client.get(short["address"], follow_redirects=False)
        rows.append(("expired", "waited past the lifetime", "expired",
                     response.headers.get("X-Refusal-Reason") == "expired"))
        os.environ.pop("QR_TTL_SECONDS", None)
        get_settings.cache_clear()

    width = [max(len(str(row[i])) for row in rows) for i in range(3)]
    lines = [
        "| Attack | What it does | Expected | Result |",
        "|---|---|---|---|",
    ]
    for attack, what, expected, ok in rows:
        lines.append(f"| {attack} | {what} | {expected} | {'refused, as expected' if ok else 'FAILED'} |")

    table = "\n".join(lines)
    print(table)

    EVIDENCE.parent.mkdir(parents=True, exist_ok=True)
    EVIDENCE.write_text(
        "# Attack results\n\n"
        f"Run on {time.strftime('%Y-%m-%d %H:%M')} against the local instance.\n\n"
        f"{table}\n\n"
        "Each row is one request to `GET /pay/{payload}.{signature}`; the reason is read from the\n"
        "`X-Refusal-Reason` response header, which the refusal page also shows in plain language.\n"
    )
    print(f"\nwritten to {EVIDENCE}")
    return 0 if all(row[3] for row in rows) else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
