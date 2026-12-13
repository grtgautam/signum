# Signum — hosting package

This folder is the upload copy of Signum. It holds only what the server needs.
Upload it to a free host and you get a working site: landing page, sign-in,
console, kiosk, payment page, offline verifier.

The application is a FastAPI app with server-rendered pages. The database is
PostgreSQL. There is no Docker and no build step.

---

## 1. What is in this folder

```
app/                  the application: routes, templates, static files, security
migrations/           one Alembic migration that creates all 13 tables
alembic.ini           migration settings
requirements.txt      what the server installs (pinned)
requirements-dev.txt  adds pytest, for the tests only
render.yaml           blueprint for the Render free plan
Procfile              the same start command, for hosts that read a Procfile
.python-version       Python version pin (3.12.8)
scripts/start.sh      migrate, then start uvicorn on $PORT
scripts/seed.py       demo data for the defence
scripts/smoke.py      end-to-end check over HTTP
tests/                the pytest suite (needs a local PostgreSQL)
.env.example          every environment variable, with the commands to make keys
```

## 2. Environment variables

Set these on the host. Nothing secret is in the code.

| Name | Needed | Meaning |
|---|---|---|
| `ENV` | yes | `prod` on a host. `prod` refuses to start with example secrets or an `http://` address. |
| `APP_BASE_URL` | yes | Public address, no slash at the end, for example `https://signum.onrender.com`. Payment addresses and QR codes are built from it. |
| `DATABASE_URL` | yes | PostgreSQL connection string. Paste the Neon string as it is. |
| `SESSION_SECRET` | yes | At least 32 characters. Signs the session cookie. |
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
the public keys that phones have seen.

`DATABASE_URL` accepts all of these forms, because the settings fix the driver
and the TLS name for you:

```
postgresql+asyncpg://user:pass@host:5432/dbname
postgresql://user:pass@host/dbname?sslmode=require
postgres://user:pass@host/dbname?sslmode=require
```

## 3. Deploy for free: Neon + Render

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
| `owner@krantas.test` | Owner, Krantas, UAB (operator) |

The password is not written here. The seed sets one password for every demo
account; it is the `PASSWORD` value at the top of `scripts/seed.py`, and the
seed prints the sign-ins when it runs. Ask the author for it in any other case.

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

## 4. What a free host does to this app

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

## 5. Start command

```bash
sh scripts/start.sh
```

It runs `python -m alembic upgrade head`, then

```bash
python -m uvicorn app.main:app --host 0.0.0.0 --port "$PORT" \
  --workers 1 --proxy-headers --forwarded-allow-ips="*"
```

Health check path: `/healthz`.

## 6. Keep it on your own computer instead (Cloudflare Tunnel + DuckDNS)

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

## 7. Run the tests (optional)

The tests use a separate database and never touch real data.

```bash
pip install -r requirements-dev.txt
python -m pytest -q
```

They expect PostgreSQL on `127.0.0.1:55432` with a database `qrpay_test`
(user `qr`, password `qr`). Change `TEST_DATABASE_URL` in the environment to
use another server. This is a local check; the host does not run it.
