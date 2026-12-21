# Signum — signed payment codes for self-service points

Signum is a multi-tenant web application for organisations that show payment QR
codes at unattended devices. Every code is signed with the organisation's own
ECDSA P-256 key, is valid for 90 seconds, and can be paid once. Several
independent organisations share one installation and cannot see each other's
data.

This folder is the one copy of Signum. It runs on this computer against a local
PostgreSQL cluster, and the same folder goes to Render unchanged. The
application is a FastAPI app with server-rendered pages. The database is
PostgreSQL. There is no Docker and no build step.

The point of the system is the proof, not the payment:

- nobody can make a valid code for an organisation without that organisation's key;
- a changed amount or kiosk breaks the signature;
- a copied code is refused the second time, and after 90 seconds;
- a phone can check the signature without calling the server;
- every tenant query carries the organisation from the session.

The payment gateway is simulated. No money moves and no card data is collected.

**Residual risk, stated plainly.** A signature protects a request that reaches
this service. It cannot stop a sticker that sends the camera to a different
website, because the platform is never contacted. That case is on the landing
page, in the attack table below, and in the test evidence. The mechanism reduces
the value of a copied code and makes a campaign of fake codes visible. It does
not remove the risk.

---

## 1. What is in this folder

```
app/                  the application: routes, templates, static files, security
migrations/           two Alembic migrations
alembic.ini           migration settings
requirements.txt      what the server installs (pinned)
requirements-dev.txt  adds pytest, for the tests only
render.yaml           blueprint for the Render free plan
Procfile              the same start command, for hosts that read a Procfile
.python-version       Python version pin (3.12.8)
Makefile              local tasks: db, migrate, seed, run, demo, test
scripts/start.sh      migrate, then start uvicorn on $PORT
scripts/seed.py       demo data for the defence
scripts/smoke.py      end-to-end check over HTTP
scripts/demo.sh       seed, then the live attack run
scripts/demo.py       the five attacks and two measurements over HTTP
scripts/attack.py     the in-process attack script
scripts/bench.py      the in-process benchmark
scripts/concurrency.py  twenty simultaneous scans of one code
scripts/race.py       the two-scan race over real HTTP
tests/                the pytest suite (needs the local PostgreSQL)
.env.example          every environment variable, with the commands to make keys
.env.production.example  the values a public install needs
.pgdata/              the local PostgreSQL 18 cluster (port 55432), ignored by git
```

The thesis build inputs are one level up, in `../thesis_assets/`: `design/`,
`screenshots/` and `evidence/`. `tools/build_thesis.py` reads them from there.

## 2. Environment variables

Set these in `.env` for a local run, or on the host. Nothing secret is in the
code.

| Name | Needed | Meaning |
|---|---|---|
| `ENV` | yes | `prod` on a host. `prod` refuses to start with example secrets or an `http://` address. |
| `APP_BASE_URL` | yes | Public address, no slash at the end, for example `https://signum.onrender.com`. Payment addresses and QR codes are built from it. |
| `DATABASE_URL` | yes | PostgreSQL connection string. Paste the Neon string as it is. |
| `SESSION_SECRET` | yes | At least 32 characters. Signs the session cookie and derives the daily key for the pseudonymous source references on security events. |
| `PLATFORM_KEK` | yes | Base64 of exactly 32 bytes. Encrypts the signing keys. |
| `PORT` | host sets it | The port uvicorn listens on. Render sets it for you. |
| `TEST_DATABASE_URL` | tests only | A second database, so the tests never touch real data. |
| `DEBUG_STATES` | no | `1` shows the demo error screens at `/verify?state=...`. |
| `QR_TTL_SECONDS` | no | Code lifetime, default `90`. Production refuses more than `300`. |
| `PAYMENT_SESSION_TTL_SECONDS` | no | Default `300`. |
| `LOGIN_MAX_FAILURES` | no | Default `5`. |
| `LOGIN_LOCK_MINUTES` | no | Default `15`. |
| `INVITE_TTL_HOURS` | no | Default `168`. |

Make the two secrets on your own computer:

```bash
python -c "import secrets;print(secrets.token_urlsafe(48))"
python -c "import base64,secrets;print(base64.b64encode(secrets.token_bytes(32)).decode())"
```

The first line makes `SESSION_SECRET`. The second makes `PLATFORM_KEK`.

**Keep `PLATFORM_KEK`.** It encrypts every organisation signing key. If it
changes, the stored private keys cannot be read, and new codes will not match
the public keys that phones have seen. Changing `SESSION_SECRET` signs
everyone out and makes new source references unlinkable to the old ones,
because the daily hashing key is derived from it.

`DATABASE_URL` accepts all of these forms, because the settings fix the driver
and the TLS name for you:

```
postgresql+asyncpg://user:pass@host:5432/dbname
postgresql://user:pass@host/dbname?sslmode=require
postgres://user:pass@host/dbname?sslmode=require
```

## 3. Run it on your own computer

The local database is the PostgreSQL 18 cluster in `.pgdata`, on port `55432`,
role `qr`, database `qrpay`.

```bash
cd signum_hosting
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt

cp .env.example .env
# set SESSION_SECRET and PLATFORM_KEK to real values

make db        # start the cluster in .pgdata on port 55432
make migrate   # alembic upgrade head
make seed      # demo organisations, kiosks and payments (skips a non-empty database)
make run       # uvicorn on 127.0.0.1:8000
```

Open <http://localhost:8000>.

The seed is idempotent: it does nothing when the database already has an
organisation. Use `python scripts/seed.py --force` to reset the demo data.

Stop the database with:

```bash
/usr/lib/postgresql/18/bin/pg_ctl -D .pgdata -m fast stop
```

### Demo accounts

Password for all: `correct horse battery staple`.

| Account | Organisation | Rights |
|---|---|---|
| `owner@evertas.test` | Evertas, UAB | owner, all locations |
| `manager@evertas.test` | Evertas, UAB | manager, Parking only |
| `viewer@evertas.test` | Evertas, UAB | read only |
| `owner@krantas.test` | Krantas, UAB | second tenant |

Registration is a step-by-step wizard: account, organisation
(business-type template and optional logo), first location, optional
first kiosk with editable amount presets (or skip it), then review
and create in one transaction. The business type only pre-fills the
kiosk template and is not stored, and there is no brand-colour
setting yet. If a first kiosk is created its secret is shown once,
then mandatory TOTP setup follows.

Two-factor authentication (TOTP) is mandatory for every real
organisation account: registration and invitation acceptance force
authenticator setup (QR scan, confirm, save the recovery codes)
before the console opens, and every sign-in then needs the password
and a 6-digit code, shown in a modal-style card after the password
step, or one recovery code. It cannot be turned off; a new or lost
phone is handled by reset/re-enrol with the password and a current
code or recovery code, never the password alone. There are exactly
two exemptions, both labelled in the interface, the privacy page and
the manual: the seeded demo accounts above (marked as demo accounts
by the seed at creation time, so the exemption cannot be claimed by
registering a demo-looking email) and the operator, who signs in to
`/ops` with the password only. `FEATURE_TOTP=0` is a documented
emergency bypass only.

The operator console is at `/ops`. The seed creates a separate
operator account, `operator@signum.test`, with its own password
(`SEED_OPERATOR_PASSWORD`, or a random one the seed prints once and
keeps in the local `.demo.json`). A demo owner is never the operator:
the public demo password cannot open `/ops`, and a demo account is
refused there even if the operator flag is set on it. To make an
operator by hand, use a dedicated account with no organisation
membership, never a demo or tenant account.

`.demo.json` holds the demo kiosk ids and secrets; it is ignored by git.

Open the kiosk page at the address of the service followed by `/kiosk`, for
example `http://127.0.0.1:8000/kiosk` on this computer, then enter a kiosk id and
its secret from `.demo.json`. The enrolment page prints that full address.

`/robots.txt` and `/sitemap.xml` list the public pages only; the console, the
kiosk and the payment pages are kept out of both.

### Run it on a phone

A phone cannot use `http://localhost:8000`; that address points at the phone.
Start a public https tunnel instead:

```bash
cloudflared tunnel --url http://localhost:8000
```

Cloudflare prints an address like `https://random-words.trycloudflare.com`.
Put that exact address, with no trailing slash and no `/pay/` part, in
`APP_BASE_URL`. Restart the server after the change. The tunnel address changes
on every start, so update `APP_BASE_URL` each time.

## 4. Deploy for free: Neon + Render

You need two free accounts. No card is needed for either.

### Step 1 — a free database on Neon

1. Open <https://console.neon.tech/signup> and make an account.
2. Click **New project**. Name it `signum`. Choose the region closest to you.
3. On the project page click **Connect**. Copy the connection string. It looks
   like this:

   ```
   postgresql://neondb_owner:xxxx@ep-cool-name-123456.eu-central-1.aws.neon.tech/neondb?sslmode=require
   ```

   Keep it. This is `DATABASE_URL`.

The free plan has no time limit. The database goes to sleep after 5 minutes
without use and wakes on the next query.

### Step 2 — a free web service on Render

1. Put this folder in a Git repository on GitHub, GitLab or Bitbucket. The
   folder is the repository root: `render.yaml` must be at the top.
   ```bash
   cd signum_hosting
   git init
   git add .
   git commit -m "Signum hosting package"
   git branch -M main
   git remote add origin https://github.com/YOUR-NAME/signum.git
   git push -u origin main
   ```
2. Open <https://dashboard.render.com/blueprints> and click **New Blueprint
   Instance**. Pick the repository. Render reads `render.yaml` and shows one
   free web service.
3. Render asks for the values marked `sync: false`:
   - `APP_BASE_URL` — write the address Render will give you. You can see it
     after the first deploy, but you must type it now; Render shows it under the
     service name as `https://signum-xxxx.onrender.com`. If you guessed wrong,
     change it in **Environment** and redeploy.
   - `DATABASE_URL` — the Neon string from step 1.
   - `PLATFORM_KEK` — the 32-byte value from section 2.
4. Click **Apply**. The first build takes a few minutes.
5. Open your service URL. The landing page must load. If it says the service is
   starting, wait one minute: a free service wakes from sleep slowly.

If you would rather not use the blueprint, make the service by hand:
**New → Web Service**, runtime **Python 3**, build command
`pip install -r requirements.txt`, start command `sh scripts/start.sh`, health
check path `/healthz`, plan **Free**, then add the variables from section 2.

### Step 3 — demo data

The database is empty after the first boot: the schema is there, the data is
not. Run the seed once from your own computer, against the Neon database:

```bash
cd signum_hosting
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt

export DATABASE_URL="postgresql://...?sslmode=require"   # the Neon string
python scripts/seed.py
```

The seed prints the sign-ins:

| Email | Role |
|---|---|
| `owner@evertas.test` | Owner, Evertas, UAB |
| `manager@evertas.test` | Manager, one location |
| `viewer@evertas.test` | Viewer, read only |
| `owner@krantas.test` | Owner, Krantas, UAB |
| `operator@signum.test` | Operator, `/ops` only, separate password (see above) |

The seed sets one password for every demo account (not the operator); it is the `PASSWORD` value at
the top of `scripts/seed.py`, and the seed prints the sign-ins when it runs.

The seed also writes `.demo.json` next to the scripts. That file is only for
`scripts/smoke.py` on your computer; the host does not need it.

Run the smoke check against the live site:

```bash
BASE_URL=https://signum-xxxx.onrender.com python scripts/smoke.py
```

### Step 4 — check that it works

1. Open the landing page. The hero holds a real signed code from a demo shop.
2. Press **Try to reuse it**. The second scan must be refused.
3. Sign in as `owner@evertas.test`. The console shows payments, kiosks, audit.
4. Open the kiosk page at your service address followed by `/kiosk`, for example
   `https://signum-xxxx.onrender.com/kiosk`. Enrol a kiosk to see that full address printed with
   its id and secret.
5. Open `/verify`. A phone can check a code without calling the server.

## 5. What a free host does to this app

Know these before you defend the work.

- **Sleep.** A free Render service sleeps after 15 minutes without traffic.
  The next request waits about one minute while it wakes. Nothing is lost: the
  data is in the database, and the session cookie stays valid because
  `SESSION_SECRET` does not change.
- **512 MB RAM.** One process, one worker, a pool of 3 database connections.
  This is enough. Do not raise `WEB_CONCURRENCY`: the rate limiter is in memory
  and each worker would count its own requests.
- **Ephemeral disk.** The filesystem is wiped on every deploy and on every
  sleep. Nothing important is written there: keys are in the database and
  sessions are in the cookie. Only `.demo.json` from the seed lives on disk, and
  only on your own computer.
- **TLS.** Render ends TLS and forwards plain HTTP. `scripts/start.sh` passes
  `--proxy-headers`, and `ENV=prod` adds HSTS and `Secure` cookies. Neon needs
  TLS, and `?sslmode=require` in the URL gives it.
- **Free Render Postgres expires after 30 days.** Use Neon instead, which has no
  time limit.
- **No file uploads.** Signum stores no images and no documents. The only
  upload-shaped input is a form field, so a read-only disk is not a problem.
- **No shell on the free plan.** Run the seed from your own computer, as in
  step 3. The start script does the migration on every boot, so a schema change
  needs no shell either.
- **Cold database.** A Neon database wakes in about a second. The start script
  retries the migration five times, so a slow first boot is not an error.

## 6. Start command

```bash
sh scripts/start.sh
```

It runs `python -m alembic upgrade head`, then

```bash
python -m uvicorn app.main:app --host 0.0.0.0 --port "$PORT" \
  --workers 1 --proxy-headers --forwarded-allow-ips="*"
```

Health check path: `/healthz`.

## 7. Keep it on your own computer with a public address (Cloudflare Tunnel + DuckDNS)

Use this if you want the app on this machine and a public address without a
host. No port is opened on the router.

1. Make a free name at <https://www.duckdns.org>, for example
   `signum-gautam.duckdns.org`. Keep the token.
2. Install the tunnel client:
   ```bash
   curl -L https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64 \
     -o ~/.local/bin/cloudflared && chmod +x ~/.local/bin/cloudflared
   ```
3. Start the app on this computer:
   ```bash
   cd signum_hosting
   APP_BASE_URL=https://signum-gautam.duckdns.org \
   SESSION_SECRET=... PLATFORM_KEK=... \
   DATABASE_URL=postgresql://qr:qr@127.0.0.1:55432/qrpay \
   PORT=8000 sh scripts/start.sh
   ```
4. In a second terminal, start a named tunnel and point it at the local port:
   ```bash
   cloudflared tunnel login
   cloudflared tunnel create signum
   cloudflared tunnel route dns signum signum-gautam.duckdns.org
   cloudflared tunnel run --url http://127.0.0.1:8000 signum
   ```
5. Open `https://signum-gautam.duckdns.org`.

Set `APP_BASE_URL` to the `https://` address: with `ENV=prod` the app refuses an
`http://` one. The computer must stay on, and the tunnel must keep running, or
the address stops.

## 8. Run the tests

The tests use a separate database and never touch real data.

```bash
pip install -r requirements-dev.txt
python -m pytest -q
```

They expect PostgreSQL on `127.0.0.1:55432` with a database `qrpay_test`
(user `qr`, password `qr`). Change `TEST_DATABASE_URL` in the environment to
use another server. This is a local check; the host does not run it.

## 9. Architecture

```
app/
  main.py            app factory, security headers, error pages
  settings.py        environment configuration; prod refuses weak values
  db.py              async engine and session
  models.py          the twelve records from the design
  access.py          the only module that scopes a query to a tenant
  deps.py            session, user, dashboard context, operator context
  security/          passwords, cookie sessions, keys, payload, rate limits, source references
  services/          orgs, kiosks, payments, demo, events, audit, risk, gateway
  routes/            public, auth, pay, kiosk, dash, operator
  templates/         Jinja pages
  static/            one stylesheet, small scripts, self-hosted fonts, images
migrations/          Alembic
scripts/             seed, live demo attacks, smoke, concurrency, race
tests/               one file per requirement, plus route and demo tests
```

Five authentication paths: public pages, the kiosk API with a device secret, the
organisation console with a password and membership, the operator console
separate from any organisation, and public key publication. The private key is
decrypted only inside the signing call and is never returned by any route.

### Tenancy

`access.resolve` reads the organisation id from the signed session cookie, then
loads the membership and the assigned locations. Dashboard queries add the
organisation filter through `access.scoped` and the location filter through
`access.location_filter`. A record from another organisation answers exactly
like a missing record: the same 404 and the same body. The optional `location`
query parameter is a filter only, accepted when it is inside the caller's scope.

## 10. Verification order

The order is part of the design and is fixed in `services/payments.py`:

1. Decode the two segments. A malformed address is refused as `bad-signature`.
2. Parse the payload only to find the key id.
3. **Check the signature** over the exact bytes received, before any field is
   trusted.
4. Read the stored row by nonce and organisation.
5. Compare the signed fields with the stored row: kiosk, amount, currency,
   expiry, key id.
6. Check the state of the organisation, the location and the kiosk.
7. Check expiry.
8. **Consume once** with one conditional
   `UPDATE ... WHERE status = 'issued' RETURNING id`.

No lock is held across a network call. The payment is claimed with a second
conditional update (`scanned -> paying`) before the gateway call, so two
confirmations cannot both create a transaction. A unique index on
`transactions.payment_request_id` is the second guard.

Every refusal writes a `security_event` with a type, a time, the kiosk if it can
be verified, and a pseudonymous source reference. The raw IP address is never
stored: the reference is a keyed hash of the normalised address (the full IPv4
address, or the IPv6 /64 network), made with a key derived from
`SESSION_SECRET` and the UTC day and bound to the organisation, so repeat
attempts from one connection link for one day and no longer. It is masked
after 30 days and its hash is removed by a cleanup that runs when new events
are written; the events themselves are deleted by that cleanup after 365
days. A successful scan writes no event and no source reference. A kiosk named
by an untrusted payload is stored separately as *claimed* and never linked as
a record of that device.

## 11. Attacks, measured

`make demo` starts a live instance if needed, seeds an empty database, and talks
HTTP to the running server. It does not use an in-process shortcut.

```bash
make demo
```

| Attack | What happens | Result |
|---|---|---|
| Substituted signature | random 64-byte signature; refused, event recorded | pass |
| Changed amount | 500 → 900 inside the signed payload; refused | pass |
| Replayed code | first scan accepted, second refused as used, event recorded | pass |
| Expired code | scanned after 91 seconds; refused as expired | pass |
| Simultaneous scans | 20 at once: 1 accepted, 19 refused as used | pass |

The scripts write their evidence to `../thesis_assets/evidence/` and
`../thesis_assets/benchmarks.md`.

## 12. Security notes

- Secrets come from the environment. `ENV=prod` refuses to start with the example
  values, with an `http://` base URL, or with a code lifetime above 300 seconds.
  The session cookie is `Secure` in production.
- Passwords, kiosk secrets and invitation tokens are stored only as hashes. The
  signing key is AES-256-GCM ciphertext under `PLATFORM_KEK`. The address behind a
  security event is stored only as the daily-keyed pseudonymous hash
  described above, never raw; the hosting provider's own access logs are
  outside Signum and may still record addresses.
- CSRF token on every state-changing console form; signed, `HttpOnly`,
  `SameSite=Lax` session cookie; strict CSP, no inline scripts or styles.
- The rate limiter is in process. One server is the deployment; a second server
  would need a shared counter. Only failed kiosk authentication is counted, so a
  busy kiosk cannot lock itself out. Address buckets group the same way the
  source reference does: one IPv4 address per bucket, IPv6 addresses sharing a
  /64 network in one bucket, an unusable address in its own hashed bucket and a
  missing address in one shared `unknown` bucket. Bucket keys live only in
  process memory, expired buckets are evicted, and the bucket count is capped.
- The gateway is simulated and declines when the description starts with
  `decline`. No email is sent: invitation links are shown once and copied.

## 13. Design record

The six corrected UML figures are in `../thesis_assets/design/`: use case, staff
flow, attacker flow, level 0 and level 1 data flow, and the entity relationship
model. Regenerate them with:

```bash
python3 thesis_assets/design/make_figures.py
```

The console screenshots used by the thesis are in
`../thesis_assets/screenshots/`, and the recorded run output is in
`../thesis_assets/evidence/`.

## 14. Photography

The landing-page hero is a slideshow of three photos made for this project and
supplied by the author: `hero-selfservice.webp` (coffee counter),
`hero-parking.webp` (parking kiosk). They
are 1344 px wide, stored as WebP. Only the first photo loads at page start; the
other two load from the page script.

Some other pages use free-licence stock photos. The
[Pexels License](https://www.pexels.com/license/) and the
[Unsplash License](https://unsplash.com/license) both allow commercial use and
do not require attribution. The credit is given here.

| File | Photo | Photographer | Licence |
|---|---|---|---|
| `hero-selfservice.webp` | A woman scans a QR code at a self-service coffee counter. | Author | Own work |
| `hero-parking.webp` | A woman scans a QR code at a rooftop parking kiosk at dusk. | Author | Own work |
| `signin-desk.webp` | A calm shop desk with an open laptop, a card terminal and a mug. | Author | Own work |
| `safety-verify.webp` | A hand holds a phone with a green tick beside a payment terminal. | Author | Own work |
| `kiosk-enrol.webp` | A small kiosk on a stand is set up on a counter. | Author | Own work |
| `kiosk-connect.webp` | A kiosk screen with a QR code and a phone held toward it. | Author | Own work |
| `error-500.webp` | A quiet small shop after closing, with the shutter half down. | Author | Own work |
| `kiosk-bg-cafe.webp` | Cafe with customers, a built-in kiosk scene. | Author | Own work |
| `kiosk-bg-parking.webp` | Parking area with cars, a built-in kiosk scene. | Author | Own work |
| `kiosk-bg-library.webp` | Library with people reading, a built-in kiosk scene. | Author | Own work |
| `register-shop.webp` | Two shop owners stand behind their counter with a card terminal. | Pexels contributor | Pexels License |
| `verify-qr.webp` | A customer scans a QR code on a phone at a card terminal. | Pexels contributor | Pexels License |
| `receipt-ledger.webp` | A handwritten restaurant bill in an open wooden bill folder. | Pexels contributor | Pexels License |

The full-size originals are in `../website-assets/`. The kiosk default
background is the existing `kiosk-scene.webp`. No page hotlinks to Pexels.
