"""The two-scan race over real HTTP against the running service.

Two separate phone clients send the same payment address at the same moment.
Exactly one must win and the other must be refused as used. Then the winner's
payment session is posted twice at once: one payment, one transaction row.

    python scripts/race.py                       # against .demo.json base_url
    BASE_URL=http://localhost:8001 python scripts/race.py

Needs the seeded demo organisation (.demo.json) and the local PostgreSQL.
Exit code 0 when every check passes, 1 otherwise.
"""

import asyncio
import json
import os
import sys
import threading
from pathlib import Path
from urllib.parse import urlsplit

import asyncpg
import httpx

ROOT = Path(__file__).resolve().parents[1]
DEMO = ROOT / ".demo.json"
DEFAULT_DSN = "postgresql://qr:qr@127.0.0.1:55432/qrpay"

results: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> bool:
    results.append((name, ok, detail))
    print(f"  {'PASS' if ok else 'FAIL'}  {name}" + (f"   [{detail}]" if detail else ""))
    return ok


def database_dsn() -> str:
    value = os.environ.get("DATABASE_URL")
    if not value:
        for line in (ROOT / ".env").read_text(encoding="utf-8").splitlines():
            if line.startswith("DATABASE_URL="):
                value = line.split("=", 1)[1].strip()
                break
    value = value or DEFAULT_DSN
    return value.replace("postgresql+asyncpg://", "postgresql://")


def transaction_count(dsn: str, request_id: str) -> int:
    async def go() -> int:
        conn = await asyncpg.connect(dsn)
        try:
            return await conn.fetchval(
                "SELECT count(*) FROM transactions WHERE payment_request_id = $1", request_id
            )
        finally:
            await conn.close()

    return asyncio.run(go())


def main() -> int:
    if not DEMO.exists():
        print("No .demo.json. Run:  python scripts/seed.py", file=sys.stderr)
        return 1

    demo = json.loads(DEMO.read_text(encoding="utf-8"))
    base = os.environ.get("BASE_URL", demo["base_url"]).rstrip("/")
    host = urlsplit(base).hostname or "127.0.0.1"
    kiosk = demo["kiosks"][0]
    auth = {"Authorization": f"Kiosk {kiosk['id']}:{kiosk['secret']}"}

    print(f"Two-scan race against {base}\n")
    issuer = httpx.Client(base_url=base, timeout=20, follow_redirects=False)
    issued = issuer.post(
        "/kiosk/api/codes",
        json={"amount_minor": 777, "currency": "EUR", "description": "Race check"},
        headers=auth,
    )
    if not check("the kiosk issues one code", issued.status_code == 200,
                 f"HTTP {issued.status_code}"):
        return 1
    data = issued.json()
    address, request_id = data["address"], data["request_id"]
    path = "/pay/" + address.split("/pay/", 1)[1]

    # ------------------------------------------------------------ two scans at once
    phones = [
        httpx.Client(base_url=base, timeout=20, follow_redirects=False),
        httpx.Client(base_url=base, timeout=20, follow_redirects=False),
    ]
    answers: list[httpx.Response | None] = [None, None]
    barrier = threading.Barrier(2)

    def scan(index: int) -> None:
        barrier.wait()
        answers[index] = phones[index].get(path)

    threads = [threading.Thread(target=scan, args=(index,)) for index in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    first, second = answers
    assert first is not None and second is not None
    accepted = [index for index, answer in enumerate(answers) if answer.status_code == 303]
    refused = [index for index, answer in enumerate(answers) if answer.status_code == 200]
    check("both scans reach the server at the same moment", len(accepted) + len(refused) == 2,
          f"{first.status_code} and {second.status_code}")
    check("exactly one scan is accepted", len(accepted) == 1, f"accepted {len(accepted)}")
    check("the other scan is refused", len(refused) == 1, f"refused {len(refused)}")
    if refused:
        loser = answers[refused[0]]
        check("the refusal names the used code",
              loser.headers.get("X-Refusal-Reason") == "used",
              loser.headers.get("X-Refusal-Reason", "none"))
        check("the losing phone gets no payment control", "<form" not in loser.text)
    if accepted:
        winner = accepted[0]
        check("the accepted scan opens the payment page",
              answers[winner].headers.get("location", "").startswith("/pay/session"))

    status = issuer.get(f"/kiosk/api/codes/{request_id}/status", headers=auth).json()
    check("the kiosk sees one scan and no payment yet", status["status"] == "scanned", status["status"])

    # ----------------------------------------------------- two confirmations at once
    session_cookie = phones[accepted[0]].cookies.get("psess") if accepted else None
    if not check("the winner holds a payment session", bool(session_cookie)):
        return 1

    # Both tab open the same payment session: the cookie goes in the header, so
    # a rename of the host cannot make the request look signed out.
    payers = [httpx.Client(base_url=base, timeout=20, follow_redirects=False) for _ in range(2)]
    paid: list[httpx.Response | None] = [None, None]
    barrier = threading.Barrier(2)

    def pay(index: int) -> None:
        barrier.wait()
        paid[index] = payers[index].post(
            "/pay/session/pay", headers={"Cookie": f"psess={session_cookie}"}
        )

    threads = [threading.Thread(target=pay, args=(index,)) for index in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    redirects = [answer for answer in paid if answer is not None and answer.status_code == 303]
    repeats = [answer for answer in paid if answer is not None and answer.status_code == 200]
    check("exactly one payment completes", len(redirects) == 1, f"completed {len(redirects)}")
    check("the second confirmation is neutral", len(repeats) == 1,
          repeats[0].headers.get("X-Refusal-Reason", "already handled") if repeats else "none")

    count = transaction_count(database_dsn(), request_id)
    check("PostgreSQL holds exactly one transaction for the code", count == 1, f"{count} rows")

    status = issuer.get(f"/kiosk/api/codes/{request_id}/status", headers=auth).json()
    check("the kiosk sees the payment", status["status"] == "paid", status["status"])

    passed = sum(1 for _, ok, _ in results if ok)
    failed = len(results) - passed
    print(f"\n{passed} passed, {failed} failed")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
