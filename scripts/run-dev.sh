#!/usr/bin/env bash
# Run the admin GUI locally (uvicorn with reload), using the project's
# virtualenv when there is one. The GUI shares the SQLite DB with the
# scanner: run the scanner with the same DB_PATH (default
# data/ikea_tracker.db).
set -euo pipefail
ROOT=$(cd "$(dirname "$0")/.." && pwd)
cd "$ROOT"

PYTHON=python3
if [ -x "./.venv/bin/python" ]; then
  PYTHON="./.venv/bin/python"
fi

HOST=${HOST:-127.0.0.1}
PORT=${PORT:-8081}
export DB_PATH="${DB_PATH:-$ROOT/data/ikea_tracker.db}"
# Plain HTTP on localhost: the session cookie cannot be Secure-only.
export SESSION_COOKIE_SECURE="${SESSION_COOKIE_SECURE:-false}"
mkdir -p "$(dirname "$DB_PATH")"

# The same server flags as the deployments (no "server" header, WebSocket
# frames up to 64 KiB), plus --reload.
exec "$PYTHON" -m uvicorn src.gui:app --host "$HOST" --port "$PORT" --no-server-header --ws-max-size 65536 --reload
