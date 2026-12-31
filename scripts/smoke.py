"""End-to-end check of the running service, over HTTP only.

It uses the credentials that `scripts/seed.py` writes to `.demo.json`, so run the
seed first.  The script walks the whole chain the thesis claims to defend:

    kiosk authenticates -> code is issued and signed -> image is served ->
    the address is opened -> the signature and the single use are checked ->
    the payment is taken once -> the kiosk sees the new status ->
    a second scan is refused -> a tampered address is refused

    python scripts/smoke.py                 # against .demo.json base_url
    BASE_URL=http://host:8000 python scripts/smoke.py

Exit code is 0 when every step passes, 1 otherwise.
"""

import json
import os
import re
import sys
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
DEMO = ROOT / ".demo.json"

results: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> bool:
    results.append((name, ok, detail))
    mark = "PASS" if ok else "FAIL"
    print(f"  {mark}  {name}" + (f"   [{detail}]" if detail else ""))
    return ok


def path_of(address: str, base: str) -> str:
    """The address is absolute; the script needs its path for the request."""
    return address.split(base, 1)[-1] if address.startswith(base) else "/pay/" + address.split("/pay/")[-1]


def main() -> int:
    if not DEMO.exists():
        print("No .demo.json. Run:  python scripts/seed.py", file=sys.stderr)
        return 1

    demo = json.loads(DEMO.read_text(encoding="utf-8"))
    base = os.environ.get("BASE_URL", demo["base_url"]).rstrip("/")
    kiosk = demo["kiosks"][0]
    auth = {"Authorization": f"Kiosk {kiosk['id']}:{kiosk['secret']}"}

    print(f"Signum smoke test against {base}\n")
    client = httpx.Client(base_url=base, timeout=15, follow_redirects=True)

    # ---------------------------------------------------------------- pages
    for url, name in (("/", "landing page"), ("/verify", "offline verification page"),
                      ("/signin", "sign-in page"), ("/kiosk", "kiosk connect page")):
        r = client.get(url)
        ok = r.status_code == 200
        if url == "/signin":
            # a form that nobody signed in for carries its own one-use token
            ok = ok and 'name="csrf"' in r.text
        check(f"GET {url} renders the {name}", ok, f"HTTP {r.status_code}")

    # ------------------------------------------------------ crawler files
    r = client.get("/robots.txt")
    check("robots.txt is served and names the sitemap",
          r.status_code == 200
          and r.headers.get("content-type", "").startswith("text/plain")
          and "Disallow: /app" in r.text and "Sitemap:" in r.text,
          f"HTTP {r.status_code}")

    r = client.get("/sitemap.xml")
    check("sitemap.xml is served as XML with absolute URLs",
          r.status_code == 200
          and "application/xml" in r.headers.get("content-type", "")
          and r.text.lstrip().startswith("<?xml")
          and f"<loc>{base}/</loc>" in r.text and "/pay" not in r.text,
          f"HTTP {r.status_code}")

    # ------------------------------------------------------- kiosk identity
    r = client.get("/kiosk/api/me", headers=auth)
    check("the kiosk authenticates with its secret",
          r.status_code == 200 and r.json().get("status") == "active", f"HTTP {r.status_code}")

    r = client.get("/kiosk/api/me", headers={"Authorization": f"Kiosk {kiosk['id']}:wrong-secret"})
    check("a wrong secret is refused", r.status_code == 401, f"HTTP {r.status_code}")

    r = client.post("/kiosk/api/codes", json={"amount_minor": 250, "currency": "EUR"})
    check("a request without a credential is refused", r.status_code == 401, f"HTTP {r.status_code}")

    # --------------------------------------------------------- issue a code
    # Kiosk 1 is the parking kiosk: it asks for a plate, and the
    # description must be one of its tariff presets.
    r = client.post("/kiosk/api/codes", headers=auth,
                    json={"amount_minor": 250, "currency": "EUR",
                          "description": "Parking 30 minutes",
                          "context_value": "SMK 001",
                          "idempotency_key": "smoke-" + __import__("secrets").token_hex(8)})
    ok = check("the kiosk receives a signed code", r.status_code == 200, f"HTTP {r.status_code}")
    if not ok:
        return 1
    issued = r.json()
    address, request_id, ref = issued["address"], issued["request_id"], issued["ref"]
    check("the answer carries an address, a reference and a QR link",
          address.startswith("http") and issued["ref"] and issued["qr_svg_url"].startswith("/kiosk/qr/"))
    check("the code has a 90-second life",
          issued["expires_at"] - int(__import__("time").time()) <= 90,
          f"{issued['expires_at'] - int(__import__('time').time())} s left")

    r = client.get(issued["qr_svg_url"])
    check("the QR image is served as SVG",
          r.status_code == 200 and "svg" in r.headers.get("content-type", ""), f"HTTP {r.status_code}")

    status = client.get(f"/kiosk/api/codes/{request_id}/status", headers=auth).json()
    check("the code starts in the issued state", status["status"] == "issued", status["status"])

    # ------------------------------------------------------ scan and verify
    phone = httpx.Client(base_url=base, timeout=15, follow_redirects=True)
    r = phone.get(path_of(address, base))
    check("the address opens the payment page", r.status_code == 200, f"HTTP {r.status_code}")
    check("the page states that the code was verified", "Server verified this code" in r.text)
    check("the page shows the signed amount", "2.50" in r.text)
    check("the page shows the reference from the payload", ref in r.text)

    status = client.get(f"/kiosk/api/codes/{request_id}/status", headers=auth).json()
    check("the kiosk sees the scan", status["status"] == "scanned", status["status"])

    # ------------------------------------------------------------- payment
    r = phone.post("/pay/session/pay")
    check("the payment completes", r.status_code == 200 and "Payment complete" in r.text,
          f"HTTP {r.status_code}")
    shown = re.search(r"<dt>Payment code</dt>\s*<dd[^>]*>([^<]+)</dd>", r.text)
    check("the result page shows a transaction reference",
          bool(shown) and len(shown.group(1).strip()) == 9,
          shown.group(1).strip() if shown else "not found")

    status = client.get(f"/kiosk/api/codes/{request_id}/status", headers=auth).json()
    check("the kiosk sees the payment", status["status"] == "paid", status["status"])

    # -------------------------------------------------------------- replay
    replay = httpx.Client(base_url=base, timeout=15, follow_redirects=True)
    r = replay.get(path_of(address, base))
    check("a second scan of the same code is refused",
          "cannot be used" in r.text, f"HTTP {r.status_code}")

    # ------------------------------------------------------------- tampering
    token = address.split("/pay/", 1)[1]
    payload_b64, signature_b64 = token.rsplit(".", 1)
    flipped = list(signature_b64)
    flipped[10] = "A" if flipped[10] != "A" else "B"
    bad = f"/pay/{payload_b64}.{''.join(flipped)}"
    r = replay.get(bad)
    check("a code with a changed signature is refused",
          "cannot be used" in r.text, f"HTTP {r.status_code}")

    # --------------------------------------------------------------- tenancy
    r = client.post("/kiosk/api/codes", headers=auth,
                    json={"amount_minor": 100, "currency": "EUR", "organisation_id": demo["organisations"][1]["id"]})
    check("a kiosk cannot name another organisation", r.status_code == 422, f"HTTP {r.status_code}")

    # ------------------------------------------------------ console (signed in)
    console = httpx.Client(base_url=base, timeout=20, follow_redirects=True)
    signin_page = console.get("/signin")
    form_token = re.search(r'name="csrf" value="([^"]+)"', signin_page.text)
    if form_token:
        console.post(
            "/signin",
            data={"email": demo["organisations"][0]["owner"],
                  "password": demo["password"], "csrf": form_token.group(1)},
        )
    r = console.get("/app/me")
    check("the account page links to the change-password form",
          r.status_code == 200 and 'href="/app/me/password"' in r.text, f"HTTP {r.status_code}")

    r = console.get("/app/kiosks")
    kiosk_link = re.search(r'href="(/app/kiosks/[A-Z0-9]{12})"', r.text)
    if kiosk_link:
        page = console.get(kiosk_link.group(1))
        check("the kiosk page prints the full kiosk address",
              page.status_code == 200 and f"{base}/kiosk" in page.text
              and "Open this address on the kiosk" in page.text,
              f"HTTP {page.status_code}")

    r = console.get("/app/me/password")
    check("the change-password form asks for the current and the new password",
          r.status_code == 200 and 'name="current"' in r.text and 'name="again"' in r.text,
          f"HTTP {r.status_code}")

    r = console.get("/app/settings")
    check("the settings page carries the shop-name form",
          r.status_code == 200 and 'action="/app/settings/name"' in r.text,
          f"HTTP {r.status_code}")

    # CSV export is POST-only, and the demo sandbox refuses it: the
    # seeded demo owner can browse but cannot export.
    r = console.get("/app/transactions/export")
    check("CSV export is not a GET download", r.status_code == 405,
          f"HTTP {r.status_code}")
    txn_page = console.get("/app/transactions")
    txn_token = re.search(r'name="csrf" value="([^"]+)"', txn_page.text)
    r = console.post(
        "/app/transactions/export",
        data={"csrf": txn_token.group(1) if txn_token else ""},
    )
    check("the demo sandbox refuses CSV export", r.status_code == 403,
          f"HTTP {r.status_code}")

    # ------------------------------------------------------ operator console
    ops = httpx.Client(base_url=base, timeout=20, follow_redirects=True)
    ops_page = ops.get("/signin")
    ops_token = re.search(r'name="csrf" value="([^"]+)"', ops_page.text)
    if ops_token:
        operator = demo.get("operator") or {}
        ops.post(
            "/signin",
            data={"email": operator.get("email", ""),
                  "password": operator.get("password", ""),
                  "csrf": ops_token.group(1)},
        )
    r = ops.get("/ops")
    check("the operator console lists the operator actions",
          r.status_code == 200 and "Latest operator actions" in r.text
          and "Signed in to the operator console" in r.text,
          f"HTTP {r.status_code}")

    # --------------------------------------------------------------- summary
    passed = sum(1 for _, ok, _ in results if ok)
    failed = len(results) - passed
    print(f"\n{passed} passed, {failed} failed")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
