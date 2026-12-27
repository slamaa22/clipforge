#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
HOST="${HOST:-127.0.0.1}"
PORT="${PORT:-8765}"
echo "Starte ClipForge // Viral Stream Autopilot Studio auf http://${HOST}:${PORT} ..."
exec uv run python -m clipper.pipeline serve --host "${HOST}" --port "${PORT}"
