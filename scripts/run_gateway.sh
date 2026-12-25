#!/bin/sh
# Gateway entrypoint: several uvicorn workers share Prometheus metrics through a multiprocess directory.
set -e
export PROMETHEUS_MULTIPROC_DIR="${PROMETHEUS_MULTIPROC_DIR:-/tmp/prom}"
rm -rf "$PROMETHEUS_MULTIPROC_DIR" && mkdir -p "$PROMETHEUS_MULTIPROC_DIR"
exec uvicorn tomato.gateway.main:app --host 0.0.0.0 --port 8000 \
  --workers "${GATEWAY_WORKERS:-2}" --loop uvloop --http httptools \
  --timeout-keep-alive 75 --no-access-log --proxy-headers --forwarded-allow-ips '*'
