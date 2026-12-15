"""Measurements for NFR-01, NFR-02 and NFR-07.

Issues and verifies 200 codes, reports median, p95, min and max in milliseconds,
and prints the QR version and address length of the longest allowed amount. Runs
once on an empty database and once on the seeded multi-organisation data.

    python scripts/bench.py
"""

import asyncio
import os
import platform
import statistics
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import httpx  # noqa: E402
import segno  # noqa: E402
from sqlalchemy import select, text  # noqa: E402

from app.db import SessionLocal  # noqa: E402
from app.main import app  # noqa: E402
from app.models import Base, Kiosk, Location, Membership, Organisation, User  # noqa: E402

BASE = "http://localhost:8000"
SAMPLES = 200
REPORT = Path(__file__).resolve().parents[2] / "thesis_assets" / "benchmarks.md"


def summarise(values: list[float]) -> dict:
    ordered = sorted(values)
    return {
        "median": statistics.median(ordered),
        "p95": ordered[int(len(ordered) * 0.95) - 1],
        "min": ordered[0],
        "max": ordered[-1],
    }


async def truncate() -> None:
    async with SessionLocal() as session:
        tables = ", ".join(f'"{name}"' for name in Base.metadata.tables)
        await session.execute(text(f"TRUNCATE {tables} CASCADE"))
        await session.commit()


async def make_kiosk(name: str):
    from app import access
    from app.services import kiosks as kiosk_service, orgs
    from app.settings import get_settings

    async with SessionLocal() as session:
        user, org = await orgs.register(
            session, org_name="Bench, UAB", email=f"bench{int(time.time())}@example.test",
            password="correct horse battery staple", location_name="Bench location",
            settings=get_settings(),
        )
        ctx = await access.resolve(session, user, org.id)
        location = (
            await session.execute(select(Location).where(Location.organisation_id == org.id))
        ).scalars().first()
        kiosk, secret = await kiosk_service.enrol(
            session, ctx, location_id=location.id, name=name
        )
        return kiosk.id, secret


async def measure(label: str) -> dict:
    transport = httpx.ASGITransport(app=app)
    kiosk_id, secret = await make_kiosk(f"Bench {label}")
    headers = {"Authorization": f"Kiosk {kiosk_id}:{secret}"}

    issue_times: list[float] = []
    verify_times: list[float] = []
    addresses: list[str] = []

    async with httpx.AsyncClient(transport=transport, base_url=BASE) as client:
        for index in range(SAMPLES):
            started = time.perf_counter()
            response = await client.post(
                "/kiosk/api/codes",
                json={"amount_minor": 500 + index, "currency": "EUR", "description": "Bench"},
                headers=headers,
            )
            issue_times.append((time.perf_counter() - started) * 1000)
            response.raise_for_status()
            address = response.json()["address"]
            addresses.append(address)

            started = time.perf_counter()
            await client.get(address, follow_redirects=False)
            verify_times.append((time.perf_counter() - started) * 1000)

    longest = max(addresses, key=len)
    qr = segno.make(longest, error="m")
    return {
        "label": label,
        "issue": summarise(issue_times),
        "verify": summarise(verify_times),
        "address_bytes": len(longest.encode()),
        "qr_version": qr.version,
    }


def row(name: str, stats: dict) -> str:
    return (
        f"| {name} | {stats['median']:.1f} | {stats['p95']:.1f} | "
        f"{stats['min']:.1f} | {stats['max']:.1f} |"
    )


async def main() -> int:
    # The rate limiter allows 12 codes a minute per kiosk, which is correct for
    # the product and useless for a 200-sample measurement. It is raised here for
    # the run only; test_sec_11_limits.py proves the real limit still applies.
    from app.security import limits

    limits.WINDOWS["kiosk_codes"] = (10_000, 60)
    limits.WINDOWS["kiosk_auth"] = (10_000, 60)

    await truncate()
    empty = await measure("empty database")

    # the seeded data set: two organisations, five kiosks, a few hundred rows
    import subprocess

    subprocess.run([sys.executable, str(Path(__file__).resolve().parent / "seed.py")],
                   check=True, capture_output=True)
    seeded = await measure("seeded database")

    header = (
        "| Measurement | Median (ms) | p95 (ms) | Min (ms) | Max (ms) |\n"
        "|---|---|---|---|---|"
    )
    body = "\n".join(
        [
            row(f"Issue a code, {empty['label']}", empty["issue"]),
            row(f"Verify a code, {empty['label']}", empty["verify"]),
            row(f"Issue a code, {seeded['label']}", seeded["issue"]),
            row(f"Verify a code, {seeded['label']}", seeded["verify"]),
        ]
    )
    table = f"{header}\n{body}"

    facts = (
        f"- Longest address: {seeded['address_bytes']} bytes, QR version {seeded['qr_version']} "
        f"at error-correction level M (limit: 415 bytes, version 15).\n"
        f"- Samples per measurement: {SAMPLES}.\n"
        f"- Machine: {platform.processor() or platform.machine()}, "
        f"{os.cpu_count()} CPUs, Python {platform.python_version()}, "
        f"PostgreSQL 18 on the same host.\n"
        f"- The client calls the application in process (ASGI transport), so the numbers include "
        f"the framework and the database but not a network round trip.\n"
    )

    print(table)
    print(facts)

    REPORT.parent.mkdir(parents=True, exist_ok=True)
    REPORT.write_text(
        "# Benchmarks\n\n"
        f"Run on {time.strftime('%Y-%m-%d %H:%M')}.\n\n"
        f"{table}\n\n{facts}\n"
        "NFR-01 asks for a median below 200 ms for issuing and for verifying a code. "
        "The measured values are reported as they are; nothing was tuned to meet the target.\n"
    )
    print(f"written to {REPORT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
