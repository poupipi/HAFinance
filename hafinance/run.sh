#!/bin/sh
set -e

mkdir -p "${HAFINANCE_DATA_DIR:-/data}/imports"
mkdir -p "${HAFINANCE_DATA_DIR:-/data}/keys"

exec uvicorn app.main:app --host 0.0.0.0 --port 8099 --proxy-headers --forwarded-allow-ips='*'
