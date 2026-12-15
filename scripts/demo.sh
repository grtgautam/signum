#!/usr/bin/env bash
# make demo: start a live instance if needed, seed an empty database, run the
# five attacks and the two measurements, then stop a server this script started.
set -euo pipefail
cd "$(dirname "$0")/.."

BASE="${DEMO_BASE_URL:-http://localhost:8000}"
STARTED=""
PID=""

if ! curl -sf "$BASE/healthz" >/dev/null 2>&1; then
  if ! pg_isready -h 127.0.0.1 -p 55432 >/dev/null 2>&1; then
    echo "PostgreSQL is not accepting connections on 127.0.0.1:55432."
    echo "Start it with 'make db' (or pg_ctl -D .pgdata start) and run make demo again."
    exit 2
  fi
  echo "Starting uvicorn on 127.0.0.1:8000…"
  python3 -m uvicorn app.main:app --host 127.0.0.1 --port 8000 >/tmp/signet-demo-server.log 2>&1 &
  PID=$!
  STARTED=1
  for _ in $(seq 1 40); do
    if curl -sf "$BASE/healthz" >/dev/null 2>&1; then break; fi
    sleep 0.25
  done
  if ! curl -sf "$BASE/healthz" >/dev/null 2>&1; then
    echo "The app did not become healthy. Read /tmp/signet-demo-server.log."
    kill "$PID" 2>/dev/null || true
    exit 1
  fi
fi

cleanup() {
  if [ -n "$STARTED" ] && [ -n "$PID" ]; then
    kill "$PID" 2>/dev/null || true
  fi
}
trap cleanup EXIT

python3 scripts/seed.py
python3 scripts/demo.py
