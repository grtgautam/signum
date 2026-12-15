"""Run the five attacks against a live instance and measure NFR-01 and NFR-02.

This script talks HTTP to a running server. It does not import the application
to handle a request, so the numbers and the refusals come from the deployed
process, not from an in-process shortcut.

    python scripts/demo.py

The server must be running and the database seeded. ``make demo`` does both.
"""

import asyncio
import json
import os
import statistics
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import httpx  # noqa: E402
import segno  # noqa: E402
from sqlalchemy import func, select  # noqa: E402

from app import access  # noqa: E402
from app.db import SessionLocal  # noqa: E402
from app.models import Location, SecurityEvent, User  # noqa: E402
from app.security import payload as payload_mod  # noqa: E402
from app.services import kiosks as kiosk_service  # noqa: E402
from app.settings import get_settings  # noqa: E402

BASE = os.environ.get("DEMO_BASE_URL", "http://localhost:8000").rstrip("/")
EVIDENCE = Path(__file__).resolve().parents[2] / "thesis_assets" / "evidence" / "attack.md"
BENCH = Path(__file__).resolve().parents[2] / "thesis_assets" / "benchmarks.md"
SAMPLES = 60


class SetupError(Exception):
    pass


async def make_kiosks(count: int) -> list[tuple[str, str]]:
    """Create kiosks through the service so the real secret hashing runs."""
    async with SessionLocal() as session:
        owner = (
            await session.execute(select(User).where(User.email == "owner@evertas.test"))
        ).scalar_one_or_none()
        if owner is None:
            raise SetupError("Run scripts/seed.py first.")
        from app.models import Membership

        membership_row = (
            await session.execute(
                select(Membership).where(Membership.user_id == owner.id)
            )
        ).scalar_one()
        ctx = await access.resolve(session, owner, membership_row.organisation_id)
        ctx.organisation.tier_limit = 200
        location = (
            await session.execute(
                select(Location).where(Location.organisation_id == ctx.org_id)
            )
        ).scalars().first()
        await session.commit()

        out = []
        stamp = int(time.time())
        for index in range(count):
            kiosk, secret = await kiosk_service.enrol(
                session, ctx, location_id=location.id, name=f"Demo {stamp}-{index}"
            )
            out.append((kiosk.id, secret))
        return out


async def issue(client: httpx.AsyncClient, kiosk: tuple[str, str], amount: int = 500) -> dict:
    response = await client.post(
        "/kiosk/api/codes",
        json={"amount_minor": amount, "currency": "EUR", "description": "Demo attack"},
        headers={"Authorization": f"Kiosk {kiosk[0]}:{kiosk[1]}"},
    )
    if response.status_code != 200:
        raise SetupError(f"Issue failed: {response.status_code} {response.text[:120]}")
    return response.json()


async def event_count(kind: str) -> int:
    async with SessionLocal() as session:
        return (
            await session.execute(
                select(func.count()).select_from(SecurityEvent).where(SecurityEvent.type == kind)
            )
        ).scalar_one()


async def main() -> int:
    try:
        health = httpx.get(f"{BASE}/healthz", timeout=5)
        health.raise_for_status()
    except Exception:
        print(f"No live instance at {BASE}. Start it first (make demo does this).")
        return 2

    kiosks = await make_kiosks(10)
    attack_kiosk = kiosks[0]
    rows: list[tuple[str, str, bool]] = []

    async with httpx.AsyncClient(base_url=BASE, follow_redirects=False, timeout=20) as client:
        # 1. substituted signature -------------------------------------------------
        before = await event_count("bad_signature")
        genuine = await issue(client, attack_kiosk)
        token = genuine["address"].split("/pay/", 1)[1]
        payload_b64, signature_b64 = token.rsplit(".", 1)
        fake = payload_mod.b64e(b"\x00" * 64)
        response = await client.get(f"/pay/{payload_b64}.{fake}")
        recorded = await event_count("bad_signature") > before
        rows.append((
            "Substituted signature",
            "a random 64-byte signature; refused" + (", event recorded" if recorded else ", NO EVENT"),
            response.headers.get("X-Refusal-Reason") == "bad-signature" and recorded,
        ))

        # 2. changed amount --------------------------------------------------------
        before = await event_count("bad_signature")
        changed = payload_mod.b64d(payload_b64).replace(b"|500|", b"|900|")
        response = await client.get(f"/pay/{payload_mod.b64e(changed)}.{signature_b64}")
        rows.append((
            "Changed amount",
            "500 -> 900 inside the signed payload; refused",
            response.headers.get("X-Refusal-Reason") == "bad-signature"
            and await event_count("bad_signature") > before,
        ))

        # 3. replayed code ---------------------------------------------------------
        before = await event_count("repeated_scan")
        first = await client.get(genuine["address"])
        second = await client.get(genuine["address"])
        recorded = await event_count("repeated_scan") > before
        rows.append((
            "Replayed code",
            "first scan accepted, second refused as used"
            + (", event recorded" if recorded else ", NO EVENT"),
            first.status_code == 303
            and second.headers.get("X-Refusal-Reason") == "used"
            and recorded,
        ))

        # 5. two scans at the same moment -----------------------------------------
        simultaneous = await issue(client, kiosks[1])
        async with httpx.AsyncClient(base_url=BASE, follow_redirects=False, timeout=20) as pool:
            results = await asyncio.gather(
                *[pool.get(simultaneous["address"]) for _ in range(20)]
            )
        accepted = sum(1 for result in results if result.status_code == 303)
        refused = sum(
            1 for result in results if result.headers.get("X-Refusal-Reason") == "used"
        )
        rows.append((
            "Simultaneous scans",
            f"20 at once: {accepted} accepted, {refused} refused as used",
            accepted == 1 and refused == 19,
        ))

        # 4. expired code ----------------------------------------------------------
        expiring = await issue(client, kiosks[2])
        print("Waiting 91 seconds for the code to expire…")
        await asyncio.sleep(91)
        response = await client.get(expiring["address"])
        rows.append((
            "Expired code",
            "scanned after 91 seconds; refused as expired",
            response.headers.get("X-Refusal-Reason") == "expired",
        ))

        # NFR-01: issue and verify timings over live HTTP --------------------------
        issue_times: list[float] = []
        verify_times: list[float] = []
        addresses: list[str] = []
        for index in range(SAMPLES):
            kiosk = kiosks[3 + (index % 7)]
            started = time.perf_counter()
            code = await issue(client, kiosk, amount=100 + index)
            issue_times.append((time.perf_counter() - started) * 1000)
            addresses.append(code["address"])
            started = time.perf_counter()
            await client.get(code["address"])
            verify_times.append((time.perf_counter() - started) * 1000)

        issue_median = statistics.median(issue_times)
        verify_median = statistics.median(verify_times)

    # NFR-02: the longest permitted address at the current base URL --------------
    settings = get_settings()
    longest_payload = payload_mod.build(
        org_id="A" * 12,
        kiosk_id="B" * 12,
        amount_minor=99_999_999,
        currency="EUR",
        iat=9_999_999_999,
        exp=9_999_999_999,
        nonce="N" * 22,
        key_id="K" * 12,
    )
    signature = b"\x00" * 64
    address = (
        f"{settings.app_base_url.rstrip('/')}/pay/"
        f"{payload_mod.b64e(longest_payload.encode())}.{payload_mod.b64e(signature)}"
    )
    qr = segno.make(address, error="m")
    nfr01 = issue_median < 200 and verify_median < 200
    nfr02 = qr.version <= 15

    header = "| Attack | What happened | Result |\n|---|---|---|"
    body = "\n".join(
        f"| {name} | {detail} | {'pass' if ok else 'FAIL'} |" for name, detail, ok in rows
    )
    table = f"{header}\n{body}"

    print()
    print(table)
    print()
    print(f"NFR-01  issue median {issue_median:.1f} ms, verify median {verify_median:.1f} ms "
          f"(limit 200 ms) — {'pass' if nfr01 else 'FAIL'}")
    print(f"NFR-02  longest address {len(address.encode())} bytes, QR version {qr.version} "
          f"at level M (limit 15) — {'pass' if nfr02 else 'FAIL'}")

    EVIDENCE.parent.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    EVIDENCE.write_text(
        "# Attack results\n\n"
        f"Run on {stamp} against `{BASE}` over HTTP, not through an in-process client.\n\n"
        f"{table}\n\n"
        "A refusal is read from `X-Refusal-Reason`, which the refusal page also states. "
        "The substituted-signature and replayed rows also count the security event in the "
        "database.\n\n"
        f"- Issues sampled for NFR-01: {SAMPLES}.\n"
        f"- Issue median: {issue_median:.1f} ms; verify median: {verify_median:.1f} ms.\n"
        f"- NFR-02: {len(address.encode())} bytes, QR version {qr.version} at level M.\n"
    )
    BENCH.write_text(
        "# Benchmarks\n\n"
        f"Run on {stamp} against `{BASE}` over HTTP.\n\n"
        "| Measurement | Median | Limit |\n|---|---|---|\n"
        f"| Issue a code | {issue_median:.1f} ms | 200 ms |\n"
        f"| Verify a code | {verify_median:.1f} ms | 200 ms |\n\n"
        f"- Samples: {SAMPLES} issue/verify pairs.\n"
        f"- Longest permitted address: {len(address.encode())} bytes.\n"
        f"- QR version at error-correction level M: {qr.version} (limit 15).\n"
        "- The client uses live HTTP to uvicorn on the same machine, so the numbers include "
        "the network stack, the framework and PostgreSQL.\n"
    )
    print(f"\nwritten to {EVIDENCE}")
    print(f"written to {BENCH}")

    return 0 if all(row[2] for row in rows) and nfr01 and nfr02 else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
