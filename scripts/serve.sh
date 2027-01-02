#!/bin/sh
# Start the online version behind the proxy of the host, which gives IP and PORT.
cd "$(dirname "$0")/.." || exit 1
set -a
. ./.env
set +a
exec .venv/bin/python -m uvicorn repaire.main:app --host "$IP" --port "$PORT" --forwarded-allow-ips "*" \
    --http repaire.server:Protocol
