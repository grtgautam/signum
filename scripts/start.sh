#!/bin/sh
# Boot: bring the database schema up to date, then serve.
#
# A fresh empty database gets all 14 tables from `alembic upgrade head`, so the
# first boot on a new host needs no manual step. The database may still be
# starting, or a serverless database may be waking up, so the migration is
# tried a few times before the boot gives up.
set -e
cd "$(dirname "$0")/.."
: "${PORT:=8000}"

attempt=1
ready=0
while [ "$attempt" -le 5 ]; do
  if python -m alembic upgrade head; then
    ready=1
    break
  fi
  echo "Database not ready (attempt $attempt of 5). Waiting 5 seconds."
  attempt=$((attempt + 1))
  sleep 5
done
if [ "$ready" -ne 1 ]; then
  echo "The migration failed. The service stops here." >&2
  exit 1
fi

# The host terminates TLS and forwards plain HTTP, so uvicorn must trust the
# forwarded headers: cookie flags and absolute addresses depend on them.
# One worker: the rate limiter is in process memory.
exec python -m uvicorn app.main:app \
  --host 0.0.0.0 \
  --port "$PORT" \
  --workers 1 \
  --proxy-headers \
  --forwarded-allow-ips="*"
