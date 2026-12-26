#!/usr/bin/env bash
set -e

node --max-old-space-size=192 wa_bridge.js &
exec uvicorn app:app --host 0.0.0.0 --port "${PORT:-8000}" --workers 1 --limit-concurrency 20
