#!/bin/sh
set -e

case "$1" in
  api)
    echo "[entrypoint] applying migrations"
    alembic upgrade head
    echo "[entrypoint] bootstrapping data (admin, rules, seed)"
    python -m seed.load
    echo "[entrypoint] starting API"
    exec uvicorn app.main:app --host 0.0.0.0 --port 8000 --proxy-headers --forwarded-allow-ips='*'
    ;;
  parser-worker)
    echo "[entrypoint] starting parser worker"
    exec python -m parsers.scheduler
    ;;
  *)
    exec "$@"
    ;;
esac
