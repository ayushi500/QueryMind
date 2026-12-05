#!/bin/sh
# Optional end-to-end UI test. Needs: Postgres from docker compose, Node 18+.  Usage: sh tests/ui/run.sh
set -e
cd "$(dirname "$0")"
[ -d node_modules ] || npm install --silent
python3 serve.py > /tmp/ui_server.log 2>&1 &
SERVER=$!
trap "kill $SERVER 2>/dev/null" EXIT
for i in $(seq 1 30); do curl -s localhost:8765/health >/dev/null 2>&1 && break; sleep 1; done
node ui_test.js
