PY ?= python3
BASE ?= http://localhost:8000

.PHONY: help install db migrate seed run demo test attack bench screenshots clean

help:
	@echo "make install   install Python dependencies"
	@echo "make db        start local PostgreSQL 18 cluster (.pgdata on port 55432)"
	@echo "make migrate   apply Alembic migrations"
	@echo "make seed      seed the demo organisation (skips a non-empty database)"
	@echo "make run       uvicorn on 127.0.0.1:8000"
	@echo "make demo      start a live instance if needed, seed, run the five attacks and NFR-01/02"
	@echo "make test      pytest"
	@echo "make attack    the older in-process attack script"
	@echo "make bench     the older in-process benchmark"
	@echo "make screenshots  capture the README screenshots (needs agent-browser)"

install:
	$(PY) -m pip install -r requirements.txt

db:
	/usr/lib/postgresql/18/bin/pg_ctl -D .pgdata -l .pgdata/logfile -o "-p 55432 -c listen_addresses=127.0.0.1 -c unix_socket_directories=/tmp" start

migrate:
	alembic upgrade head

seed:
	$(PY) scripts/seed.py

run:
	$(PY) -m uvicorn app.main:app --host 127.0.0.1 --port 8000

demo:
	DEMO_BASE_URL=$(BASE) sh scripts/demo.sh

test:
	$(PY) -m pytest -q

attack:
	$(PY) scripts/attack.py

bench:
	$(PY) scripts/bench.py

screenshots:
	@echo "Capture with agent-browser; the committed images are in docs/screenshots/."

clean:
	rm -rf __pycache__ app/__pycache__ app/*/__pycache__ tests/__pycache__ scripts/__pycache__
