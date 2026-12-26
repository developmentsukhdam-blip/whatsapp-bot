#!/usr/bin/env bash
set -e

node wa_bridge.js &
exec uvicorn app:app --host 0.0.0.0 --port "${PORT:-8000}"
